"""インデックス作成 — ソース(ファイル · DB のビュー)を読み、変更されたドキュメントだけを入れ直す。

- 1つのドキュメントの失敗はそのドキュメントだけを失敗として数え、以前のインデックスを保つ(次回の実行でやり直す)。
- ルートがない、または照会に失敗した場合はそのソースをスキップする — 「すべて消えた」と解釈してインデックスを消すことはしない。
- 閲覧ロールは、model-serving の確認やソースの読み取りより先に合わせる — 設定でソースを絞ったなら、そのあと何が失敗しても今から絞られる。
"""
from __future__ import annotations

import fnmatch
import hashlib
import logging
import threading
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from psycopg_pool import ConnectionPool

from . import chunker, pdf, pii
from .config import Settings, Source
from .db import vector_literal
from .upstream import ModelServing

log = logging.getLogger(__name__)


class ModelServingDown(RuntimeError):
    """model-serving に接続できない — 埋め込みを作れないので、取り込みを始めない(閲覧ロールだけは合わせてある)。"""


class AlreadyRunning(RuntimeError):
    pass


class UnknownSource(RuntimeError):
    pass


@dataclass
class SourceReport:
    source: str
    where: str
    documents: int = 0
    indexed: int = 0
    chunks: int = 0
    skipped: int = 0
    deleted: int = 0
    noText: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    masked: dict[str, int] = field(default_factory=dict)      # 隠した件数(種類ごと、変更のない文書も含む)


def row_markdown(key: str, title: str | None, body: str | None) -> str:
    """DB の行 → ドキュメントのテキスト。タイトルがドキュメントの見出し(# )になり、引用に表示される。"""
    t = " ".join((title or "").split()) or key
    return f"# {t}\n\n{(body or '').strip()}\n"


class Ingestor:
    def __init__(self, settings: Settings, pool: ConnectionPool, ms: ModelServing, sources: list[Source]):
        self._s, self._pool, self._ms, self._sources = settings, pool, ms, sources
        self._lock = threading.Lock()

    def run(self, only: str | None = None) -> list[dict]:
        if not self._lock.acquire(blocking=False):
            raise AlreadyRunning()
        try:
            picked = [s for s in self._sources if only is None or s.name == only]
            if only is not None and not picked:
                raise UnknownSource(only)
            for s in picked:
                self._apply_roles(s)
            # 先に model-serving を確かめる — 途中で気づいて 500 になるより、始める前に理由を返す。
            try:
                self._ms.model()
            except Exception as e:  # noqa: BLE001
                raise ModelServingDown() from e
            return [asdict(self._source(s)) for s in picked]
        finally:
            self._lock.release()

    def _apply_roles(self, s: Source) -> None:
        roles = list(s.allowed_roles)
        with self._pool.connection() as conn:
            conn.execute("UPDATE drag.document SET allowed_roles = %s WHERE source = %s AND allowed_roles IS DISTINCT FROM %s",
                         (roles, s.name, roles))
            conn.commit()

    def _select(self, query: str, limit: int | None = None) -> tuple[list[tuple], list[str]]:
        with self._pool.connection() as conn:
            conn.read_only = True      # 設定に誤って書かれた SQL 文が何も変更できないようにする
            try:
                cur = conn.execute(query)
                return (cur.fetchall() if limit is None else cur.fetchmany(limit)), [d.name for d in cur.description]
            finally:
                conn.rollback()
                conn.read_only = False

    def _masker(self, s: Source) -> pii.Masker | None:
        if not s.mask:
            return None
        names = [r[0] for r in self._select(s.mask_names_query)[0]] if s.mask_names_query else []
        masker = pii.Masker(names, keep=s.mask_names_except, sections=s.mask_names_sections)
        if masker.too_short:
            log.warning("ソース %s: 1 文字の名前 %d 件は隠せない", s.name, masker.too_short)
        if masker.kept:             # 名前そのものはログに残さない
            log.warning("ソース %s: 業務の言葉と同じ名前 %d 件は隠さない(mask_names_except)", s.name, masker.kept)
        return masker

    # ---- ソースの読み取り: (key, テキストを返す関数)
    def _items(self, s: Source):
        if s.query:
            rows, names = self._select(s.query, self._s.max_rows + 1)
            if len(rows) > self._s.max_rows:
                raise RuntimeError(f"行数が DR_MAX_ROWS({self._s.max_rows}) を超えている")
            i = {n: names.index(n) for n in ("doc_key", "title", "body")}
            keys = [r[i["doc_key"]] for r in rows]
            if any(not k for k in keys) or len(set(keys)) != len(keys):
                raise RuntimeError("doc_key が空か、重複している")
            return "(database)", [(r[i["doc_key"]], (lambda r=r: row_markdown(r[i["doc_key"]], r[i["title"]], r[i["body"]])))
                                  for r in rows]
        root = Path(s.root).resolve()
        if not root.is_dir():
            raise FileNotFoundError(str(root))
        files = sorted(f for f in root.rglob("*") if f.is_file() and ".git" not in f.relative_to(root).parts
                       and any(fnmatch.fnmatch(f.name, g) for g in s.include))

        def reader(f: Path):
            def read() -> str:
                if f.stat().st_size > self._s.max_file_bytes:
                    raise OSError(f"ファイルが大きすぎる: {f.stat().st_size} bytes")
                return f.read_text(encoding="utf-8-sig")
            return read

        items = []
        for f in files:
            key = f.relative_to(root).as_posix()
            if f.suffix.lower() != ".pdf":
                items.append((key, reader(f)))
                continue
            try:
                found = pdf.pages(f, max_bytes=self._s.pdf_max_bytes, max_pages=self._s.pdf_max_pages)
            except Exception as e:  # noqa: BLE001 — 開けない PDF は、その PDF だけを失敗として数える
                def broken(e=e):
                    raise e
                items.append((key, broken))
                continue
            items += [(f"{key}#page={n}", (lambda t=text: t)) for n, text in found]
        return str(root), items

    def _source(self, s: Source) -> SourceReport:
        try:
            where, items = self._items(s)
            # 隠す名前は文章のあとに読む(間に登録された名前も入る)。読めなければこのソースを止める — 名前が残ったまま入れない。
            masker = self._masker(s)
        except Exception as e:  # noqa: BLE001 — 理由が何であれ、このソースだけをスキップする
            log.warning("ソース %s を読み取れなかった — スキップする(インデックスはそのまま): %r", s.name, e)
            return SourceReport(s.name, s.root or "(database)", failed=["(読み取り失敗)"])
        rep = SourceReport(s.name, where, documents=len(items))
        roles = list(s.allowed_roles)
        with self._pool.connection() as conn:
            indexed = dict(conn.execute("SELECT path, content_hash FROM drag.document WHERE source = %s", (s.name,)).fetchall())
            conn.rollback()
        # モデル名を先に取得する — 取得できなければ埋め込みもできないので、ソース全体を止める(例外は上に伝わる)。
        model = self._ms.model()
        sig = chunker.signature(self._s.chunk_max_chars)
        keep: set[str] = set()
        masked: Counter = Counter()
        for key, read in items:
            try:
                text = read()
                # ハッシュより前に隠す — 元の文章はハッシュ · チャンク · 埋め込み · タイトルのどこにも入らない。
                if masker:
                    text, found = masker.mask(text)
                    masked += found
                digest = hashlib.sha256(text.encode("utf-8") + b"\0" + sig.encode()).hexdigest() + "|" + model
                if indexed.get(key) == digest:
                    keep.add(key)
                    rep.skipped += 1
                    continue
                chunks = chunker.chunk(text, self._s.chunk_max_chars)
                if not chunks:
                    rep.noText.append(key)
                    continue
                vectors: list[list[float]] = []
                for i in range(0, len(chunks), self._s.embed_batch):
                    m, vs = self._ms.embed([c.content for c in chunks[i:i + self._s.embed_batch]], "passage")
                    if m != model:
                        raise RuntimeError(f"埋め込みモデルが実行中に変わった: {model} → {m}")
                    vectors.extend(vs)
                self._replace(s.name, key, chunker.title(text), digest, model, roles, chunks, vectors)
                keep.add(key)
                rep.indexed += 1
                rep.chunks += len(chunks)
            except Exception as e:  # noqa: BLE001
                log.warning("インデックス作成に失敗 %s:%s — %r", s.name, key, e)
                rep.failed.append(key)
                # 以前のインデックスはそのまま残す。開けなかった PDF は、そのページすべてを残す。
                keep.update(p for p in indexed if p == key or p.startswith(key + "#page="))
        gone = [p for p in indexed if p not in keep]
        if gone:
            with self._pool.connection() as conn:
                conn.execute("DELETE FROM drag.document WHERE source = %s AND path = ANY(%s)", (s.name, gone))
                conn.commit()
        rep.deleted = len(gone)
        rep.masked = dict(masked)
        log.info("インデックス %s — ドキュメント %d · 再インデックス %d (チャンク %d) · 変更なし %d · 削除 %d · テキストなし %d · 失敗 %d · マスク %s", s.name,
                 rep.documents, rep.indexed, rep.chunks, rep.skipped, rep.deleted, len(rep.noText), len(rep.failed), rep.masked)
        return rep

    def _replace(self, source, path, title, digest, model, roles, chunks, vectors) -> None:
        """ドキュメント1つを丸ごと置き換える — 1トランザクション。途中で落ちれば以前のインデックスが残る。"""
        with self._pool.connection() as conn:
            conn.execute("DELETE FROM drag.document WHERE source = %s AND path = %s", (source, path))
            doc_id = conn.execute(
                "INSERT INTO drag.document (source, path, title, content_hash, embed_model, allowed_roles)"
                " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id", (source, path, title, digest, model, roles)).fetchone()[0]
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO drag.chunk (document_id, ordinal, heading, content, embedding) VALUES (%s, %s, %s, %s, %s::public.vector)",
                    [(doc_id, c.ordinal, c.heading, c.content, vector_literal(v)) for c, v in zip(chunks, vectors)])
            conn.commit()

    def stats(self) -> list[dict]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT d.source, count(DISTINCT d.id), count(c.id), max(d.indexed_at), min(d.allowed_roles::text)"
                " FROM drag.document d LEFT JOIN drag.chunk c ON c.document_id = d.id GROUP BY d.source ORDER BY d.source").fetchall()
            conn.rollback()
        return [{"source": r[0], "documents": r[1], "chunks": r[2], "indexedAt": r[3].isoformat() if r[3] else None,
                 "allowedRoles": r[4]} for r in rows]

"""PDF → ページごとの Markdown。1 ページを 1 ドキュメントにするので、引用にページ番号が出る(rules/01.pdf#page=4)。

文字情報だけを読む。画像だけのページ(スキャン)は空になり、取り込みの noText に数えられる — OCR はしない。
PDFium はスレッドセーフではない。取り込みは Ingestor のロックで 1 本ずつ動くので、ここでは排他しない。
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pypdfium2 as pdfium

CJK = r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff々]"
# 折り返しで切れた文だけをつなぐ — 短い行は表や図のラベルなので、つなぐと別の項目が 1 語になる。
MIN_WRAPPED = 15
WRAP_END, WRAP_START = re.compile(rf"(?:{CJK}|、)$"), re.compile(rf"^{CJK}")
# 作成ソフトが入れる、内容を表さないタイトル。<4D69… は文字コードを誤って 16 進数のまま入れたもの。
JUNK_TITLE = re.compile(r"^(microsoft (word|powerpoint|excel)|powerpoint ?プレゼンテーション|スライド ?\d*|untitled|無題|名称未設定|タイトル|title|文書\d*|<[0-9a-f]{8})|"
                        r"\.(docx?|pptx?|xlsx?|pdf|indd|ai)$", re.I)


def clean(text: str) -> str:
    """見た目が同じ別の文字(部首 · 全角数字)をそろえ、文字化けした記号を除き、折り返しで切れた文をつなぐ。"""
    text = unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn", "Cs") else " " for c in text)
    out: list[str] = []
    wrapped = False                                    # 直前の「元の行」が、折り返しに見える長さだったか
    for line in (" ".join(x.split()) for x in text.split("\n")):
        if out and wrapped and WRAP_START.match(line):
            out[-1] += line
        else:
            # 本文の # や ``` を、Markdown の見出し · コードとして読ませない。
            out.append("\\" + line if re.match(r"#{1,6}\s|```|~~~", line) else line)
        wrapped = len(line) >= MIN_WRAPPED and bool(WRAP_END.search(line))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def title_of(meta_title: str | None, stem: str) -> str:
    t = " ".join(unicodedata.normalize("NFKC", meta_title or "").split())
    readable = t and not JUNK_TITLE.search(t) and all(unicodedata.category(c)[0] != "C" for c in t)
    return t[:120] if readable else stem


def pages(path: Path, *, max_bytes: int, max_pages: int) -> list[tuple[int, str]]:
    """[(1 から始まるページ番号, Markdown)]。文字のないページは空文字。開けない · 大きすぎるなら例外。"""
    size = path.stat().st_size
    if size > max_bytes:
        raise OSError(f"PDF が大きすぎる: {size} bytes")
    doc = pdfium.PdfDocument(path)
    try:
        if len(doc) > max_pages:
            raise OSError(f"PDF のページが多すぎる: {len(doc)}")
        title = title_of(doc.get_metadata_value("Title"), path.stem)
        out = []
        for i in range(len(doc)):
            page = doc[i]
            textpage = page.get_textpage()
            body = clean(textpage.get_text_bounded())
            textpage.close()
            page.close()
            out.append((i + 1, f"# {title}\n\n## {i + 1} ページ\n\n{body}\n" if body else ""))
        return out
    finally:
        doc.close()

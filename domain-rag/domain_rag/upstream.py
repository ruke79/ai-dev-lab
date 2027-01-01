"""上流の呼び出し — model-serving(埋め込み · リランク) · Ollama(回答) — とサーキットブレーカー。"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, TypeVar

import httpx

T = TypeVar("T")


class CircuitOpen(RuntimeError):
    pass


class Saturated(CircuitOpen):
    """同時に呼べる数の上限に達している — 上流の失敗ではないので、遮断器の失敗には数えない。"""


class CircuitBreaker:
    """直近 window 回のうち min_calls 回以上を観測し、失敗が半数以上なら open_s 秒間は呼び出さない。
    その後、試験呼び出し probes 回がすべて成功すれば閉じ、1 回でも失敗すれば再び開く。
    max_concurrent(0 = 上限なし)を超える同時の呼び出しは、待たせずに Saturated で断る — 遅い上流を待つ呼び出しが
    スレッドを使い切ると、その上流を使わないリクエストまで止まるため(experiments/05-llm-degradation)。"""

    def __init__(self, name: str, *, window: int = 20, min_calls: int = 10, failure_rate: float = 0.5,
                 open_s: float = 30.0, probes: int = 3, max_concurrent: int = 0, clock: Callable[[], float] = time.monotonic):
        self.name, self.min_calls, self.failure_rate, self.open_s, self.probes = name, min_calls, failure_rate, open_s, probes
        self.max_concurrent, self._in_flight = max_concurrent, 0
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: deque[bool] = deque(maxlen=window)
        self._state = "closed"
        self._opened_at = 0.0
        self._probe_started = 0
        self._probe_ok = 0

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "open" and self._clock() - self._opened_at >= self.open_s:
                return "half_open"
            return self._state

    def call(self, fn: Callable[[], T]) -> T:
        with self._lock:
            if self.max_concurrent and self._in_flight >= self.max_concurrent:
                raise Saturated(self.name)
            if self._state == "open":
                if self._clock() - self._opened_at < self.open_s:
                    raise CircuitOpen(self.name)
                self._state, self._probe_started, self._probe_ok = "half_open", 0, 0
            if self._state == "half_open":
                if self._probe_started >= self.probes:
                    raise CircuitOpen(self.name)
                self._probe_started += 1
            self._in_flight += 1
        try:
            result = fn()
        except Exception:
            self._record(False)
            raise
        finally:
            with self._lock:
                self._in_flight -= 1
        self._record(True)
        return result

    def _record(self, ok: bool) -> None:
        with self._lock:
            if self._state == "half_open":
                if not ok:
                    self._open()
                else:
                    self._probe_ok += 1
                    if self._probe_ok >= self.probes:
                        self._state = "closed"
                        self._calls.clear()
                return
            self._calls.append(ok)
            if len(self._calls) >= self.min_calls and self._calls.count(False) / len(self._calls) >= self.failure_rate:
                self._open()

    def _open(self) -> None:
        self._state, self._opened_at = "open", self._clock()
        self._calls.clear()


class ModelServing:
    def __init__(self, base_url: str, *, timeout_s: float = 30.0, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_s, connect=2.0), transport=transport)

    def model(self) -> str:
        """埋め込みモデルの名前 — ハッシュに含まれる(モデルを変えるとすべて再インデックス)。"""
        r = self._http.get("/health")
        r.raise_for_status()
        return str(r.json()["embed"])

    def embed(self, texts: list[str], kind: str) -> tuple[str, list[list[float]]]:
        r = self._http.post("/embed", json={"texts": texts, "kind": kind})
        r.raise_for_status()
        body = r.json()
        if len(body["vectors"]) != len(texts):
            raise RuntimeError("埋め込みの数がリクエストと一致しない")
        return body["model"], body["vectors"]

    def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        r = self._http.post("/rerank", json={"query": query, "documents": documents})
        r.raise_for_status()
        return [(int(x["index"]), float(x["score"])) for x in r.json()["results"]]


class Ollama:
    def __init__(self, base_url: str, model: str, *, num_ctx: int = 8192, timeout_s: float = 180.0,
                 num_gpu: int | None = None, num_thread: int | None = None, keep_loaded: bool = False, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_s, connect=2.0), transport=transport)
        self._model = model
        # keep_alive はリクエストごとに上書きされる — 1 つでも付け忘れると、そのあと既定の 5 分で下ろされる。
        self._keep = {"keep_alive": -1} if keep_loaded else {}
        self._options = {"num_ctx": num_ctx, "temperature": 0, **({} if num_gpu is None else {"num_gpu": num_gpu}),
                         **({} if num_thread is None else {"num_thread": num_thread})}
        self._vision = False

    def chat(self, system: str, user: str) -> tuple[str, str]:
        """(モデル名, 回答)。回答が空なら例外 — 空の回答を回答として返さない。"""
        return self._chat(system, user, None, None)

    def chat_json(self, system: str, user: str, schema: dict, *, images: list[str] | None = None) -> str:
        """JSON スキーマで出力を制約した回答(Ollama の structured outputs)。images: base64 の画像(画像を扱えるモデルのみ)。"""
        return self._chat(system, user, schema, images)[1]

    def load(self) -> None:
        """モデルを載せて、下ろされないようにする。options は回答のときと同じにする — 違うと Ollama が載せ直す。"""
        self._http.post("/api/chat", json={"model": self._model, "messages": [], "stream": False, "options": self._options,
                                           "keep_alive": -1}).raise_for_status()

    def unload(self) -> None:
        """モデルを下ろして GPU メモリを返す。"""
        self._http.post("/api/chat", json={"model": self._model, "messages": [], "stream": False, "keep_alive": 0},
                        timeout=5.0).raise_for_status()

    def supports_vision(self) -> bool:
        """このモデルが画像を扱えるか(/api/show の capabilities)。分からなければ「扱えない」とする。"""
        if not self._vision:
            r = self._http.post("/api/show", json={"model": self._model})
            r.raise_for_status()
            caps = r.json().get("capabilities")
            self._vision = isinstance(caps, list) and "vision" in caps
        return self._vision

    def _chat(self, system: str, user: str, schema: dict | None, images: list[str] | None) -> tuple[str, str]:
        body = {"model": self._model, "stream": False, "think": False,
                "options": self._options, **self._keep,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user, **({"images": images} if images else {})}]}
        if schema is not None:
            body["format"] = schema
        r = self._http.post("/api/chat", json=body)
        r.raise_for_status()
        body = r.json()
        content = ((body.get("message") or {}).get("content") or "").strip()
        if not content:
            raise RuntimeError("Ollama の回答が空である")
        return str(body.get("model") or self._model), content


class PlayerRefused(RuntimeError):
    """player サービスがロール不足で断った(403)。落ちているのではない — 呼び出し側は障害(503)と区別する。"""


class PlayerData:
    """player サービスの定型照会。要求者のロール · ID をそのまま渡す — 向こうでもう一度確認する。"""

    def __init__(self, base_url: str = "", *, http=None, timeout_s: float = 10.0):
        self._http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_s, connect=2.0))

    def lookup(self, name: str, username: str, title: str | None, roles, user_id: str | None, others=(), genres=()) -> dict:
        headers = {"User-Role": ",".join(roles)}
        if user_id:
            headers["User-Id"] = user_id
        r = self._http.post(f"/api/player/lookups/{name}", headers=headers,
                            json={"username": username, "title": title, "others": list(others)[:20], "genres": list(genres)})
        r.raise_for_status()
        return r.json()

    @staticmethod
    def _headers(roles, user_id):
        return {"User-Role": ",".join(roles), **({"User-Id": user_id} if user_id else {})}

    @staticmethod
    def _refused(r) -> None:
        if r.status_code == 403:
            raise PlayerRefused()

    def reports(self, status: str, roles, user_id: str | None) -> list[dict]:
        r = self._http.get("/api/player/reports", params={"status": status}, headers=self._headers(roles, user_id))
        self._refused(r)
        r.raise_for_status()
        return r.json()["reports"]

    def report(self, report_id: int, roles, user_id: str | None) -> dict | None:
        r = self._http.get(f"/api/player/reports/{report_id}", headers=self._headers(roles, user_id))
        if r.status_code == 404:
            return None
        self._refused(r)
        r.raise_for_status()
        return r.json()

    def attachment(self, report_id: int, attachment_id: int, roles, user_id: str | None) -> tuple[str, bytes] | None:
        """通報の証拠画像 (Content-Type, バイト列)。なければ None。"""
        r = self._http.get(f"/api/player/reports/{report_id}/attachments/{attachment_id}", headers=self._headers(roles, user_id))
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.headers.get("content-type", "application/octet-stream"), r.content

    def delete_attachment(self, report_id: int, attachment_id: int, reason: str, roles, user_id: str | None) -> dict | None:
        """証拠画像の中身を消す。{id, sha256, deletedAt}。なければ None。もう消えていても同じ結果が返る。"""
        r = self._http.post(f"/api/player/reports/{report_id}/attachments/{attachment_id}/delete", json={"reason": reason},
                            headers=self._headers(roles, user_id))
        if r.status_code == 404:
            return None
        self._refused(r)
        r.raise_for_status()
        return r.json()

    def decide(self, report_id: int, decision: str, resolution: str | None, note: str, roles, user_id: str | None) -> int:
        """判定を書き込み、HTTP ステータスを返す(200 · 400 · 404 · 409 · 422)。403 は PlayerRefused、それ以外は例外。"""
        r = self._http.post(f"/api/player/reports/{report_id}/decision",
                            json={"decision": decision, "resolution": resolution, "note": note}, headers=self._headers(roles, user_id))
        self._refused(r)
        if r.status_code not in (200, 400, 404, 409, 422):
            r.raise_for_status()
        return r.status_code


class RagSearch:
    """質問サービスの /api/rag/search — 判定事例の検索。"""

    def __init__(self, base_url: str = "", *, http=None, timeout_s: float = 20.0):
        self._http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_s, connect=2.0))

    def search(self, question: str, sources: list[str], top_k: int, roles) -> dict:
        r = self._http.post("/api/rag/search", json={"question": question, "sources": sources, "topK": top_k, "includeContent": True},
                            headers={"User-Role": ",".join(roles)})
        r.raise_for_status()
        return r.json()


class PaymentGateway:
    """決済ゲートウェイ(契約は payment_sandbox.py)。リトライしない — 成否が不明な請求は purchase.confirm が問い合わせて整理する。"""

    def __init__(self, base_url: str = "", *, http=None, timeout_s: float = 10.0):
        self._http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_s, connect=2.0))

    def charge(self, reference: str, amount: str, currency: str, method: str) -> str:
        r = self._http.post("/charges", json={"reference": reference, "amount": amount, "currency": currency, "method": method})
        r.raise_for_status()
        return r.json()["status"]

    def status(self, reference: str) -> str | None:
        r = self._http.get(f"/charges/{reference}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["status"]

    def refund(self, reference: str) -> None:
        self._http.post(f"/charges/{reference}/refund").raise_for_status()

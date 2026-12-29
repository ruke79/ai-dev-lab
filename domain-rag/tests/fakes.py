"""テスト用の上流 — 落としたり復旧させたりできる。"""
from __future__ import annotations

import hashlib
import math

DIM = 16


class Down(RuntimeError):
    pass


class FakeModelServing:
    """文字 2-gram ハッシュ埋め込み(同じ単語を共有すれば近くなる) · 単語の重なりによるリランク。"""

    def __init__(self):
        self.down = self.rerank_down = False
        self.name = "fake:hash16"
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.down:
            raise Down("model-serving down")

    def model(self):
        self._check()
        return self.name

    def embed(self, texts, kind):
        self._check()
        return self.name, [self._vec(t) for t in texts]

    def rerank(self, query, documents):
        self._check()
        if self.rerank_down:
            raise Down("rerank down")
        q = set(_grams(query))
        return sorted(((i, len(q & set(_grams(d))) / (len(q) or 1)) for i, d in enumerate(documents)), key=lambda x: -x[1])

    @staticmethod
    def _vec(text):
        v = [0.0] * DIM
        for g in _grams(text):
            v[int(hashlib.md5(g.encode()).hexdigest(), 16) % DIM] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]


def _grams(text):
    t = "".join(text.split())
    return [t[i:i + 2] for i in range(len(t) - 1)]


class FakeOllama:
    def __init__(self, reply="答えです [1]。"):
        self.down = False
        self.reply = reply
        self.calls = 0
        self.last = None

    def chat(self, system, user):
        self.calls += 1
        if self.down:
            raise Down("ollama down")
        self.last = (system, user)
        return "fake-llm", self.reply

    vision = True
    reading = {"kind": "chat", "summary": "協力プレイのチャット画面。sample_player_04 が味方を妨害すると発言している。",
               "lines": ["sample_player_04: わざと落としてやる", "ｓａｍｐｌｅ＿ｐｌａｙｅｒ＿０１: やめてください", "連絡は 090-1234-5678"]}

    def supports_vision(self):
        if self.down:
            raise Down("ollama down")
        return self.vision

    def chat_json(self, system, user, schema, *, images=None):
        if images is not None:                        # スクリーンショットの読み取り
            self.vision_calls = getattr(self, "vision_calls", 0) + 1
            if self.down:
                raise Down("ollama down")
            self.last_vision = (system, user, schema, images)
            return self.reading if isinstance(self.reading, str) else __import__("json").dumps(self.reading, ensure_ascii=False)
        self.calls += 1
        self.router_calls = getattr(self, "router_calls", 0) + 1
        if self.down:
            raise Down("ollama down")
        if "genres" in schema["properties"]:          # 一般名詞 → 登録済みのジャンル
            self.genre_calls = getattr(self, "genre_calls", 0) + 1
            return self.genres if isinstance(self.genres, str) else __import__("json").dumps({"genres": self.genres}, ensure_ascii=False)
        if "lookup" not in schema["properties"]:      # 通報審査の提案
            self.last_review = (system, user, schema)
            return self.review if isinstance(self.review, str) else __import__("json").dumps(self.review, ensure_ascii=False)
        self.last_router = (system, user, schema)
        return self.route if isinstance(self.route, str) else __import__("json").dumps(self.route)

    review = {"decision": "actioned", "resolution": "warning", "note": "同種の事例では初回は警告としている [1]。",
              "checks": ["メッセージ履歴で妨害の事実を確認する"]}

    genres: list | str = []
    route = {"lookup": "none", "username": None, "title": None}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeGateway:
    """payment_sandbox と同じ契約。down = 到達しない、lose_response = 請求は成立したが応答が失われた。"""

    def __init__(self):
        self.charges, self.calls, self.down, self.lose_response = {}, [], False, False

    def charge(self, reference, amount, currency, method):
        if self.down:
            raise Down("gateway down")
        self.calls.append(("charge", reference, amount, currency, method))
        self.charges.setdefault(reference, "declined" if method == "declined_card" else "approved")
        if self.lose_response:
            raise Down("timeout")
        return self.charges[reference]

    def status(self, reference):
        if self.down:
            raise Down("gateway down")
        return self.charges.get(reference)

    def refund(self, reference):
        if self.down:
            raise Down("gateway down")
        self.charges[reference] = "refunded"

"""定型照会の一覧 — プレイヤー1人のデータを、決められた SQL だけで読む。

LLM は SQL を書かない。できるのはこの一覧から1つを選び、引数(username · title)を抜き出すことだけであり、
その値はコードが検査したうえでバインド変数としてのみ渡される。一覧 · 説明はクエリサービス(選択)と player サービス(実行)が共用する。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

USERNAME = re.compile(r"[A-Za-z0-9_-]{3,32}")
MAX_ROWS = 50
# 通報に対して取れる措置 — 提案(モデル)と判定(人)の両方をこの一覧で検査する。
RESOLUTIONS = ("warning", "7day_suspension", "30day_suspension", "permanent_ban")
# 1人のデータである — カスタマーサポート · 管理者のみ。
ROLES = ("CS", "ADMIN")


@dataclass(frozen=True)
class Lookup:
    name: str
    description: str            # 選択用のモデルが読む
    label: str                  # 回答の資料の見出し
    columns: tuple[str, ...]    # 結果の列名(資料にそのまま出る)
    sql: str                    # %(username)s · %(title)s(ILIKE パターンまたは NULL) · %(genres)s(配列または NULL)だけを使う
    # タイトルのある照会はジャンルも出す — 質問が「レースゲーム」のような一般名詞のとき、モデルが行と結び付ける手がかりはこの列だけ。
    roles: tuple[str, ...] = ROLES


# ジャンルでの絞り込みは件数の上限より先に SQL で行う — 上限で切れたあとの行からジャンルを探すと、持っているものを見落とす。
GENRE = "(%(genres)s::text[] IS NULL OR t.genre = ANY(%(genres)s::text[]))"
TITLE = "(%(title)s::text IS NULL OR t.title_name ILIKE %(title)s OR si.item_name ILIKE %(title)s)"

# 取り消された所有権は行としては残る。日時の列から読み取らせず、いまの状態を言葉で出す。
STATE, ACTIVE, REVOKED = "いまの状態", "有効", "取消済み"

CATALOG: dict[str, Lookup] = {x.name: x for x in (
    Lookup("entitlements", "プレイヤーが持っている所有権(ゲーム・DLCを持っているか、いつ・どう取得したか、返金で取り消されたか)",
           "所有権(Entitlement)", ("商品", "対象タイトル", "ジャンル", STATE, "取得方法", "取得日時", "取消日時", "決済の状態"), f"""
        SELECT si.item_name, t.title_name, t.genre, CASE WHEN e.revoked_at IS NULL THEN '{ACTIVE}' ELSE '{REVOKED}' END,
               e.acquisition_type, e.acquired_at, e.revoked_at, tx.status
          FROM player.entitlements e
          JOIN player.players p ON p.id = e.player_id
          JOIN player.store_items si ON si.id = e.store_item_id
          LEFT JOIN player.titles t ON t.id = si.title_id
          LEFT JOIN player.transactions tx ON tx.id = e.transaction_id
         WHERE p.username = %(username)s AND {TITLE} AND {GENRE}
         ORDER BY e.acquired_at DESC, e.id DESC"""),
    Lookup("transactions", "プレイヤーの決済履歴(購入・決済の失敗・返金、金額、支払い方法)",
           "決済履歴(Transaction)", ("商品", "対象タイトル", "ジャンル", "金額", "通貨", "支払い方法", "状態", "日時"), f"""
        SELECT si.item_name, t.title_name, t.genre, tx.amount, tx.currency, tx.payment_method, tx.status, tx.created_at
          FROM player.transactions tx
          JOIN player.players p ON p.id = tx.player_id
          JOIN player.store_items si ON si.id = tx.store_item_id
          LEFT JOIN player.titles t ON t.id = si.title_id
         WHERE p.username = %(username)s AND {TITLE} AND {GENRE}
         ORDER BY tx.created_at DESC, tx.id DESC"""),
    Lookup("subscriptions", "プレイヤーのサブスクリプション(会員プランに加入しているか、期間、自動更新、状態)",
           "サブスクリプション(Subscription)", ("プラン", "状態", "開始日", "終了日", "自動更新"), """
        SELECT si.item_name, s.status, s.start_date, s.end_date, s.auto_renew
          FROM player.subscriptions s
          JOIN player.players p ON p.id = s.player_id
          JOIN player.store_items si ON si.id = s.store_item_id
         WHERE p.username = %(username)s AND (%(title)s::text IS NULL OR si.item_name ILIKE %(title)s)
         ORDER BY s.start_date DESC, s.id DESC"""),
    Lookup("reports_against", "プレイヤーが受けた通報(件数、理由、審査の状態、措置)",
           "このプレイヤーに対する通報(Report)", ("通報番号", "理由の分類", "状態", "措置", "対象タイトル", "ジャンル", "通報日時", "審査日時"), f"""
        SELECT r.id, r.reason, r.status, r.resolution, t.title_name, t.genre, r.created_at, r.reviewed_at
          FROM player.reports r
          JOIN player.players p ON p.id = r.reported_id
          LEFT JOIN player.titles t ON t.id = r.title_id
         WHERE p.username = %(username)s AND (%(title)s::text IS NULL OR t.title_name ILIKE %(title)s) AND {GENRE}
         ORDER BY r.created_at DESC, r.id DESC"""),
    Lookup("trophies", "プレイヤーが獲得したトロフィー",
           "獲得トロフィー(PlayerTrophy)", ("対象タイトル", "ジャンル", "トロフィー", "レア度", "獲得日時"), f"""
        SELECT t.title_name, t.genre, tr.trophy_name, tr.rarity, pt.earned_at
          FROM player.player_trophies pt
          JOIN player.players p ON p.id = pt.player_id
          JOIN player.trophies tr ON tr.id = pt.trophy_id
          JOIN player.titles t ON t.id = tr.title_id
         WHERE p.username = %(username)s AND (%(title)s::text IS NULL OR t.title_name ILIKE %(title)s) AND {GENRE}
         ORDER BY pt.earned_at DESC"""),
)}


def allowed(roles) -> list[Lookup]:
    return [x for x in CATALOG.values() if set(x.roles) & set(roles)]


def _unfiltered(lookup: Lookup, title: str, truncated: bool) -> str:
    """登録のない名前で聞かれたときの見出し。「ない」と言い切ってよいのは、ジャンルの言葉で、全行を出しているときだけ —
    書き間違い(星ふる王国)まで「持っていない」にすると、持っているものを否定してしまう。"""
    text = f"\n- 絞り込み: なし(「{title}」というタイトル · 商品は登録されていないため、絞り込まずに表示。"
    if "ジャンル" in lookup.columns:
        text += f"「{title}」がジャンルを指す言葉なら、下の各行のジャンルで判断する。"
        text += ("ただし下の行は一部だけなので、当てはまる行がなくても「ない」とは言い切らない。" if truncated
                 else "どの行のジャンルにも当てはまらなければ、当たるものはない(持っていない)と答える。")
    return text + (f"「{title}」がタイトルや商品の名前なら、書き間違いの可能性がある。「持っていない」とは答えず、"
                   "よく似た名前の行があればその行を示し、なければその名前の登録が見つからないと答える)")


def _state(lookup: Lookup, rows: list, state: str) -> list:
    i = lookup.columns.index(STATE)
    return [r for r in rows if r[i] == state]


def shortfall(lookup: Lookup, username: str, title: str | None, result: dict, genres=()) -> str | None:
    """モデルが「見つかりません」と答えたとき、代わりにコードが言い切れること。数えたのは SQL なので、推測は入らない。"""
    if not result["found"]:
        return f"プレイヤー「{username}」は登録されていません。"
    if result.get("truncated"):
        return None                                   # 全部を見ていない — ないとは言えない
    what = f"「{title}」に当たる" if title and (genres or not result.get("titleIgnored")) else ""
    if genres:
        what = f"「{title}」(ジャンル: {'、'.join(genres)})に当たる"
    if not result["rows"]:
        if title and not what:
            return None                               # 名前もジャンルも分からなかった — 書き間違いかもしれない
        return f"{username} の{lookup.label}に、{what}記録はありません(0 件)。"
    if STATE in lookup.columns and what and not _state(lookup, result["rows"], ACTIVE):
        return f"{username} は{what}有効な所有権を持っていません。取り消された所有権が {len(result['rows'])} 件あります。"
    return None


def partial(result: dict) -> str | None:
    """上限で切れたことは、資料に書くだけでは回答に出てこない。コードが必ず付ける。"""
    return f"※ 件数が多いため、新しい順に {len(result['rows'])} 件だけを見た回答です。これより古い記録は含まれていません。" if result.get("truncated") else None


def render(lookup: Lookup, username: str, title: str | None, result: dict, genres=()) -> str:
    """照会結果 → 回答の資料。なければ、ないと書く — 空の結果も答えである(「持っていない」)。"""
    head = f"[業務データ: {lookup.label}]\n- 対象プレイヤー: {username}"
    if genres:
        head += f"\n- 絞り込み: 質問の「{title}」に当たるジャンル({'、'.join(genres)})だけを表示"
    elif title:
        head += _unfiltered(lookup, title, bool(result.get("truncated"))) if result.get("titleIgnored") else f"\n- 絞り込み: {title}"
    if not result["found"]:
        return head + f"\n\nプレイヤー「{username}」は登録されていません。"
    if not result["rows"]:
        return head + "\n- 件数: 0\n\n該当するデータはありません。"
    lines = [" / ".join(f"{c}: {'なし' if v is None else v}" for c, v in zip(lookup.columns, row)) for row in result["rows"]]
    if STATE in lookup.columns:
        # 有効なものと取り消されたものを見出しで分ける — 1 つの表に混ぜると、取り消しを見落とした回答が出る。
        sections, n = [], 0
        for state, heading in ((ACTIVE, "いま持っている所有権"), (REVOKED, "取り消された所有権(返金など。いまは持っていない)")):
            part = [line for line, row in zip(lines, result["rows"]) if row[lookup.columns.index(STATE)] == state]
            sections.append(f"### {heading}: {len(part)} 件\n" + "\n".join(f"{n + i}. {line}" for i, line in enumerate(part, 1)))
            n += len(part)
        body = "\n\n".join(x.rstrip() for x in sections)
    else:
        body = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))
    more = "\n(件数が多いため、新しい順に一部だけを表示しています。)" if result.get("truncated") else ""
    return head + f"\n- 件数: {len(lines)}\n\n" + body + more

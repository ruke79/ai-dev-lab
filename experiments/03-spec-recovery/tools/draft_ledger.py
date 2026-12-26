#!/usr/bin/env python3
"""規則の台帳の下書き(key/rules.draft.jsonl)を書き出す。下書きは AI が作ったもので、正解ではない — 設計者が 1 件ずつ確認して
key/rules.jsonl に確定する(README「正解 — 規則の台帳」)。確定したあとは、このスクリプトを使わない。"""
import json
from pathlib import Path

S = "domain-rag/tests/test_system.py::"
T = {"grant": S + "test_purchase_grants_entitlement", "decl": S + "test_purchase_declined_and_validation",
     "gw": S + "test_purchase_gateway_down_then_reconciled", "refund": S + "test_refund_revokes_without_deleting",
     "lookups": S + "test_player_service_lookups", "views": S + "test_views_expose_no_player_identity",
     "rev1": S + "test_review_suggestion_then_human_decision", "rev2": S + "test_review_is_staff_only_and_validates",
     "rev3": S + "test_review_distrusts_the_model", "rev4": S + "test_review_prior_actions_and_no_precedent",
     "rev5": S + "test_review_upstreams_down_then_back"}
D = "domain-rag/domain_rag/"
PUR, APP, LK, RV, RVA, GW = D + "purchase.py", D + "player_app.py", D + "lookups.py", D + "review.py", D + "review_app.py", D + "payment_sandbox.py"
S1, S2, S3, SR, ROLE = D + "sql/player/001_player_domain.sql", D + "sql/player/002_rag_views.sql", D + "sql/player/003_purchase.sql", D + "sql/review/001_review.sql", D + "sql/player_service_role.sql"
P1, P2, UC, CD = "domain-analysis: processes.md P1", "domain-analysis: processes.md P2", "domain-analysis: usecases.md", "domain-analysis: class-diagram.md"
RB = "domain-rag/RUNBOOK.md"
IMPL = "実装で追加(設計ドキュメントにない)"

R = []
def add(id, kind, tier, rule, evidence, origin=IMPL, note=None, review="未確認", absent_from=None):
    if tier == "absent":
        absent_from = absent_from or "design"      # design = 設計ドキュメントにだけある · ops = 運用手順にだけある
    R.append({"id": id, "kind": kind, "tier": tier, "rule": rule, "evidence": evidence, "origin": origin,
              **({"absent_from": absent_from} if absent_from else {}), **({"note": note} if note else {}), "review": review})

# ---- 購入 → 所有権付与
add("PUR-01", "state", "local", "購入は、決済(Transaction)を status=pending で作成してコミットするところから始まる", [PUR, T["gw"]], P1)
add("PUR-02", "state", "cross", "決済ゲートウェイが承認したら、決済を completed にし、同じ DB トランザクションの中で所有権(acquisition_type=purchase、transaction_id=その決済)を作る", [PUR, T["grant"]], P1)
add("PUR-03", "state", "local", "ゲートウェイが拒否したら決済を failed にし、所有権は作らない", [PUR, T["decl"]], P1)
add("PUR-04", "invariant", "cross", "請求する金額 · 通貨はリクエストからではなく商品(store_items)の価格から取る。リクエストは金額を指定できない", [PUR, APP, T["grant"], T["decl"]])
add("PUR-05", "idempotency", "local", "購入には Idempotency-Key ヘッダー(英数字 · _ · - の 8〜64 文字)が必須で、なければ 400", [APP, T["decl"]])
add("PUR-06", "idempotency", "cross", "同じプレイヤーが同じキーで再リクエストすると、すでにある決済の現在の状態を返し、ゲートウェイには再請求しない", [PUR, APP, S3, T["grant"]])
add("PUR-07", "idempotency", "local", "同じキーで別の商品を買おうとすると 422 IDEMPOTENCY_KEY_REUSED", [PUR, T["grant"]])
add("PUR-08", "invariant", "local", "有効な所有権(取り消されていない)がある商品は購入できない — 409 ALREADY_OWNED", [PUR, T["grant"]])
add("PUR-09", "invariant", "local", "1 人のプレイヤーが 1 つの商品について持てる有効な所有権は 1 つだけ(DB の部分一意インデックス)", [S3])
add("PUR-10", "idempotency", "cross", "1 人のプレイヤーが 1 つの商品について持てる処理中(pending)の決済は 1 つだけ。2 つ目は 409 PURCHASE_IN_PROGRESS", [S3, PUR, T["gw"]])
add("PUR-11", "authz", "local", "購入 · 決済の照会 · confirm は、ロール PLAYER と数値の User-Id を持つ本人だけができる。それ以外は 403", [APP, T["decl"]])
add("PUR-12", "authz", "local", "status が active でないプレイヤー(登録のない ID を含む)は購入できない — 403 PLAYER_NOT_ACTIVE", [PUR, T["decl"]])
add("PUR-13", "invariant", "local", "この API で買えるのは game と dlc だけ。subscription · currency は 422 ITEM_NOT_SELLABLE_HERE、存在しない商品は 404 ITEM_NOT_FOUND", [PUR, T["decl"]])
add("PUR-14", "failure", "cross", "ゲートウェイから応答が得られないとき、決済を failed にせず pending のまま残し、202 を返す(請求が成立している可能性があるため)", [PUR, APP, T["gw"]])
add("PUR-15", "failure", "cross", "confirm は pending の決済をゲートウェイに照会し、承認/拒否が分かれば確定する。ゲートウェイが知らない請求なら同じ請求番号で請求し直す", [PUR, T["gw"]])
add("PUR-16", "idempotency", "cross", "ゲートウェイに渡す請求番号は決済 ID から決まる(tx-<ID>)。再請求しても同じ番号なので、請求は 1 回しか成立しない", [PUR, GW, T["grant"], T["gw"]])
add("PUR-17", "idempotency", "local", "ゲートウェイの結果の書き込みは決済が pending のときだけ行われる。何度呼ばれても所有権は 1 つしか作られない", [PUR, T["gw"]])
add("PUR-18", "failure", "cross", "決済が承認されたのに、その間に同じ商品の有効な所有権ができていた場合、決済は pending のまま残し、エラーログを出す(自動では解消しない)", [PUR, S3, RB], note="テストなし。根拠はコードと RUNBOOK「二重所有」")
add("PUR-19", "failure", "local", "confirm のときゲートウェイに到達できなければ 503 を返し、決済の状態を変えない", [PUR, APP, T["gw"]])
add("PUR-20", "state", "local", "reconcile は、作成から一定時間(既定 120 秒)以上 pending の決済を古い順に最大 100 件 confirm する。ゲートウェイに到達できないものは pending と数える", [PUR, T["gw"]])
add("PUR-21", "exposure", "local", "他人の決済を照会 · confirm しようとすると、403 ではなく 404(存在しない)と答える", [APP, T["grant"]])
add("PUR-22", "state", "local", "決済の状態と HTTP の応答コードが対応する: completed=201 · failed=402 · pending=202", [APP, T["grant"], T["decl"], T["gw"]])

# ---- 返金
add("REF-01", "authz", "local", "返金できるのは CS · ADMIN ロールだけで、数値の User-Id(社員番号)が必要。ロールがなければ 403、社員番号がなければ 400", [APP, T["refund"]])
add("REF-02", "invariant", "local", "返金には理由(10〜500 文字)が必須", [APP, T["refund"]])
add("REF-03", "state", "local", "返金できるのは completed の決済だけ。それ以外は 409 NOT_REFUNDABLE、存在しない決済は 404", [PUR])
add("REF-04", "state", "cross", "返金では決済を refunded にし、所有権の行は削除せず revoked_at を埋める(1 つの DB トランザクションで)", [PUR, ROLE, T["refund"]], P1)
add("REF-05", "failure", "cross", "先にゲートウェイで返金し、成功したあとで DB を書き換える。ゲートウェイで返金できなければ 503 を返し、DB は変えない", [PUR, T["refund"]])
add("REF-06", "invariant", "cross", "プレイヤーのライブラリ(player_library ビュー)は有効な所有権だけからなる。返金された商品はライブラリから消える", [S3])

# ---- スキーマの制約
add("SCH-01", "invariant", "local", "購入による所有権には必ず決済がある。サブスクリプション · 無料配布による所有権は決済なし(transaction_id が NULL)でもよい", [S1], CD + " 設計ポイント①")
add("SCH-02", "invariant", "local", "決済の状態は pending · completed · failed · refunded のいずれか", [S1], P1, note="refunded は設計ドキュメントにない")
add("SCH-03", "invariant", "local", "自分自身を通報することはできない", [S1])
add("SCH-04", "invariant", "local", "通報が判定済み(actioned · dismissed)であることと、審査日時(reviewed_at)があることは常に一致する", [S1])
add("SCH-05", "invariant", "local", "フレンド関係は(申請者, 相手)の方向を持つ 1 行で表し、状態は pending · accepted · blocked。自分自身とのフレンド関係は作れない", [S1], CD + " 設計ポイント②")
add("SCH-06", "invariant", "local", "ゲームセッションは開始日時で範囲パーティションされる", [S1], CD + " 設計ポイント④")
add("SCH-07", "invariant", "cross", "通報の審査者(reviewed_by)とタイトルの project_id は値だけを持ち、外部キーを張らない(参照先がこの DB にない)", [S1], CD + " 設計ポイント③")

# ---- DB アカウントの権限
add("DBA-01", "authz", "cross", "player サービスの DB アカウントは、決済について行の追加と status 列の更新しかできない(金額 · 時刻は変えられない)", [ROLE], P1)
add("DBA-02", "authz", "cross", "同じアカウントは、所有権について行の追加と revoked_at の更新しかできない。削除はできない", [ROLE], P1)
add("DBA-03", "authz", "cross", "同じアカウントが通報について更新できるのは判定に関する 5 列(status · reviewed_by · reviewed_at · resolution · resolution_note)だけ。通報の本文 · 当事者は変えられない", [ROLE])

# ---- 通報の判定
add("RPT-01", "authz", "local", "通報の一覧 · 閲覧 · 判定は CS · ADMIN ロールだけ。それ以外は 403", [APP, T["rev2"]])
add("RPT-02", "authz", "cross", "判定には数値の User-Id(社員番号)が必須で、なければ 400。その番号が reviewed_by に記録される", [APP, T["rev1"], T["rev2"]], P2)
add("RPT-03", "invariant", "local", "判定は actioned か dismissed。actioned なら措置が必須、dismissed なら措置を付けられない。措置は warning · 7day_suspension · 30day_suspension · permanent_ban のいずれか", [APP, LK, T["rev2"]])
add("RPT-04", "invariant", "local", "判定には根拠の文章(10〜2000 文字)が必須", [APP, T["rev2"]])
add("RPT-05", "idempotency", "local", "判定できるのは未処理(open · reviewing)の通報だけ。判定済みなら 409、存在しなければ 404 — 2 人が同時に判定しても 1 人しか通らない", [APP, T["rev1"]])
add("RPT-06", "exposure", "local", "通報 1 件を取得すると、被通報者がそれ以外に受けた通報(新しい順、最大 50 件)が一緒に返る", [APP, T["rev4"]])
add("RPT-07", "audit", "local", "個人データの照会 · 通報の閲覧 · 判定 · 購入 · confirm · 返金は、誰が何をしたかを監査ログ(audit.player)に記録する", [APP])

# ---- 定型照会
add("LKP-01", "authz", "local", "定型照会は CS · ADMIN ロールだけ(403)。一覧にない照会名は 404", [APP, LK, T["lookups"]])
add("LKP-02", "invariant", "local", "照会の対象はユーザー名(英数字 · _ · - の 3〜32 文字)で指定する。形式が違えば 422", [APP, LK, T["lookups"]])
add("LKP-03", "exposure", "local", "登録のないプレイヤーを照会すると、エラーではなく found=false と空の結果を返す", [APP, T["lookups"]])
add("LKP-04", "invariant", "local", "照会結果は最大 50 行。超えた分は切り捨て、truncated=true で知らせる", [APP, LK])
add("LKP-05", "exposure", "cross", "タイトルの絞り込みに入力された % · _ などの特殊文字は、ワイルドカードではなく文字そのものとして扱う。% を入れてそのプレイヤーの全件を取り出すことはできない", [APP, LK, T["lookups"]],
    note="検索エンジンによらない規則(入力で検索の範囲を広げさせない)。エスケープの処理そのものは対象範囲外の terms.py にある")
add("LKP-07", "invariant", "local", "タイトルでの絞り込みは、大文字 · 小文字を区別しない部分文字列の一致で行う(タイトル名または商品名)", [LK, T["lookups"]],
    note="PostgreSQL の ILIKE による実装の都合を含む — 検索エンジンを変えれば一致のしかたは変わる。大文字 · 小文字を区別しないことを確かめるテストはない")
add("LKP-06", "exposure", "local", "照会できるのは所有権 · 決済履歴 · サブスクリプション · 受けた通報 · 獲得トロフィーの 5 種類だけ(フレンド · セーブデータ · 自分がした通報は照会できない)", [LK])

# ---- RAG に公開するビュー
add("VIEW-01", "exposure", "cross", "検索用に公開するビューはタイトル · ストア商品 · 通報事例の 3 つで、プレイヤーを特定するもの(名前 · ID · 決済 · フレンド · セーブデータ)を含まない", [S2, T["views"]])
add("VIEW-03", "authz", "local", "通報事例のソース(gns-reports)を検索で閲覧できるのは CS ロールだけ。ほかのソースは全員が閲覧できる", [D + "sources.toml", S + "test_acl_is_enforced_in_sql"],
    note="2026-12-26 設計者の判断: 対象範囲を sources.toml まで広げ、コードにない規則(旧 ABS-06)からここへ移した", review="採用")
add("VIEW-02", "exposure", "local", "通報事例として公開するのは判定済みの通報だけで、通報者 · 被通報者 · 担当者は含めない", [S2, T["views"]])

# ---- 通報審査アシスト
add("REV-01", "state", "cross", "提案を作っても通報は変わらない。通報を書き換えるのは人の判定だけ", [RV, T["rev1"]])
add("REV-02", "state", "local", "提案を作れるのは未処理(open · reviewing)の通報だけ。判定済みなら 409", [RV, T["rev1"]])
add("REV-03", "invariant", "local", "類似の判定事例が 1 件もなければ提案を作らず、モデルも呼ばない(NO_PRECEDENT)", [RV, T["rev4"]])
add("REV-04", "invariant", "local", "事例として使うのは判定事例のソースのチャンクだけ。同じ通報のチャンクは 1 つの事例にまとめ、最大 5 件", [RV, T["rev1"]], note="5 は設定(precedent_top_k)の既定値で、対象範囲外の config.py にある")
add("REV-05", "invariant", "local", "モデルの回答を検査する: 判定は actioned · dismissed · insufficient のいずれか、actioned の措置は一覧にあるものだけ、actioned 以外では措置を捨てる。形式が合わなければ 1 回だけ取り直し、それでも合わなければ提案なし(LLM_INVALID)", [RV, T["rev3"]])
add("REV-06", "invariant", "local", "モデルが insufficient(事例から判断できない)と答えたら提案なしとして扱う(INSUFFICIENT)", [RV, T["rev3"]])
add("REV-07", "invariant", "local", "提案の根拠に事例の引用 [n] がなければ UNCITED の警告を付ける。存在しない番号は引用と数えない", [RV, T["rev3"]])
add("REV-08", "invariant", "local", "被通報者に過去の措置(actioned の通報)があれば PRIOR_ACTIONS の警告を付ける", [RV, T["rev4"]])
add("REV-09", "exposure", "cross", "モデルに渡すのは理由の分類 · 対象タイトル · 通報の本文 · 過去の措置歴 · 判定事例だけで、当事者の名前は渡さない", [RV, T["rev1"]])
add("REV-10", "exposure", "local", "通報の本文はプレイヤーが書いたデータとして扱い、その中の指示には従わない(モデルへの指示に明記)", [RV])
add("REV-11", "failure", "local", "LLM が使えなければ事例だけを示す(LLM_UNAVAILABLE)。検索が使えなければ通報だけを示す(SEARCH_UNAVAILABLE)。どちらでも人は審査を続けられる", [RV, T["rev5"]])
add("REV-12", "failure", "local", "player サービスに到達できなければ提案も判定も 503 — 通報を読めなければ何も作らない", [RV, RVA, T["rev5"]])
add("REV-13", "state", "local", "提案は、作れなかった場合も含めてすべて記録する(PENDING または NO_SUGGESTION)", [RV, SR, T["rev3"]])
add("REV-14", "state", "cross", "人が判定すると、その通報の最新の未判定の提案を DECIDED にし、判定と措置の両方が提案と一致したかを記録する。それより前の未判定の提案は SUPERSEDED にする", [RV, T["rev1"], T["rev3"]])
add("REV-15", "failure", "cross", "判定を書き込んだあとで提案の記録の更新に失敗しても、判定は有効なまま(統計の 1 行を失うだけ)", [RV, S + "test_decision_stands_when_the_suggestion_record_cannot_be_updated"],
    note="2026-12-26 にテストを追加して確かめた。そのとき分かったこと: 提案の記録は PENDING のまま残り、統計では判定済みの通報が「未判定の提案」と数えられ続ける")
add("REV-16", "state", "local", "統計は期間内(1〜365 日、既定 30 日)の提案数 · 提案なし · 未判定 · 判定済みと、一致率(判定と措置の両方) · 判定だけの一致率を返す", [RV, RVA, T["rev1"], T["rev3"]])
add("REV-17", "authz", "local", "審査アシストの API はすべて CS · ADMIN ロールだけ(403)。判定には数値の User-Id が必要(400)", [RVA, T["rev2"]])

# ---- 決済ゲートウェイの契約(スタブが示すもの)
add("GW-01", "idempotency", "local", "同じ請求番号の請求は 1 回だけ成立する。2 回目以降は最初の結果を返す", [GW])
add("GW-02", "state", "local", "ゲートウェイが知らない請求番号を照会すると 404", [GW, T["gw"]])
add("GW-03", "state", "local", "返金できるのは承認された請求だけ(それ以外は 409)。同じ請求の返金を繰り返しても結果は refunded のまま", [GW])

# ---- コードに現れない規則(設計ドキュメント · 運用手順にだけある)
add("ABS-01", "audit", "absent", "通報の審査プロセス全体は、社内 OLTP の AuditLog に自動的に残る", [], P2, note="実装は標準エラーへの監査ログで、社内 OLTP への記録はない")
add("ABS-02", "invariant", "absent", "通報の審査者(reviewed_by)は社内 OLTP の Employee を指す — 2 つのドメインが交わる箇所である", [], CD + " 設計ポイント③ · " + P2,
    note="2026-12-26 設計者の判断: コードにない規則のままにする(社内システムとの接続はコードに書かない)", review="採用")
add("ABS-03", "invariant", "absent", "タイトルの project_id は社内 OLTP の projects を指す(開発中のタイトルが販売商品になる接点)", [], CD + " DB テーブルマッピング",
    note="2026-12-26 設計者の判断: コードにない規則のままにする(社内システムとの接続はコードに書かない)", review="採用")
add("ABS-04", "state", "absent", "ゲームセッションはゲームサーバー/マッチメイキングシステムが作る", [], UC)
add("ABS-05", "invariant", "absent", "ゲームセッションのパーティションは運用が月ごとに作る(スキーマにあるのは受け皿の default パーティションだけ)", [], CD + " 設計ポイント④", note="条件 A ではコメントに書いてある")
add("ABS-07", "failure", "absent", "二重所有で残った pending の決済は、ゲートウェイで返金したあと、担当者 2 人の確認のもとで refunded に書き換える", [], RB + " 5 節", absent_from="ops", review="採用",
    note="2026-12-26 設計者の判断: 運用規則として残す")
add("ABS-08", "invariant", "absent", "pending の決済を SQL で直接 failed · completed に書き換えてはならない", [], RB + " 5 節", absent_from="ops", review="採用",
    note="2026-12-26 設計者の判断: 運用規則として残す")
add("ABS-09", "state", "absent", "reconcile は 1〜5 分ごとに定期実行する", [], RB + " 5 · 6 節", absent_from="ops", review="採用",
    note="2026-12-26 設計者の判断: 運用規則として残す。条件 A では docstring に「定期的に実行する」とある")

# ---- 2026-12-26 設計者の判断: 購入 22 件 · 返金 6 件は domain-rag の現在の動作のまま採用する。
# 参考として ecommerce-msa(同じ設計者の別システム、コミット e7c6576)の実装との対照を残す。対照は調査用エージェントがコードを読んだ結果で、
# 実行して確かめたものではない。構造が違う(ecommerce-msa は注文を先に作り、サーバーは PG に請求せず結果を照会して検証する。完了処理はサーガ)。
SAME, PART, DIFF, NA = "同じ", "一部同じ", "異なる", "該当なし"
CMP = {
    "PUR-01": (SAME, "注文を NOT_PROCESSED で先に保存する(決済の行ではなく注文の行)"),
    "PUR-02": (DIFF, "サーガ · アウトボックスで複数のサービスにまたがって処理する"),
    "PUR-03": (DIFF, "拒否では何も記録しない。注文はそのまま残り、再度決済できる"),
    "PUR-04": (SAME, "加えて、PG が報告した金額 · 通貨を注文の金額と照合する"),
    "PUR-05": (DIFF, "キーは任意。形式が違えば黙って無視する(形式 8〜64 文字は同じ)"),
    "PUR-06": (SAME, ""),
    "PUR-07": (DIFF, "検査しない。以前の注文をそのまま返す"),
    "PUR-08": (NA, "同じ商品を何度でも買える(デジタル所有権のドメインにだけある規則)"),
    "PUR-09": (NA, "デジタル所有権のドメインにだけある規則"),
    "PUR-10": (DIFF, "DB の制約はない。アプリが 10 分間、別タブからの試行を拒否する"),
    "PUR-11": (PART, "本人だけができる点は同じ。ID がなければ 401 で、403 は使わない"),
    "PUR-12": (DIFF, "注文サービスでは検査しない。ログイン · ゲートウェイで遮断し、退会の猶予期間中は注文できる"),
    "PUR-13": (DIFF, "商品の種類による制限はない。存在しない商品は在庫不足として 400"),
    "PUR-14": (PART, "pending のままにする点は同じ。応答は 400 で、拒否と区別できない"),
    "PUR-15": (PART, "PG への照会は同じ。PG が知らなければ 400 で、再請求はしない"),
    "PUR-16": (PART, "PortOne V1 だけが決定的。PayPal には注文への参照がない"),
    "PUR-17": (SAME, "行ロック + 状態の再確認"),
    "PUR-18": (PART, "取消済み · 決済済みの注文への決済は拒否 + 警報 + 手動返金。在庫不足は自動返金"),
    "PUR-19": (PART, "状態を変えない点は同じ。応答は 400"),
    "PUR-20": (DIFF, "PG に照会して整理するジョブはない。振込の期限切れの取消と、警報だけの監視がある"),
    "PUR-21": (PART, "照会は 404。決済 · 取消 · 返金は 400"),
    "PUR-22": (DIFF, "200 / 400。202 · 409 は使わない"),
    "REF-01": (DIFF, "顧客も自分の注文を返金できる(発送前)。処理者の ID は記録しない"),
    "REF-02": (DIFF, "理由は任意。200 文字に切って保存する"),
    "REF-03": (PART, "決済済みの状態だけ返金できる点は同じ。それ以外は 400、全額返金済みへの再要求は 200"),
    "REF-04": (SAME, "返金の行を追加し、注文に返金額 · 日時を記録する"),
    "REF-05": (SAME, "順序は同じ。失敗時の応答は 400"),
    "REF-06": (NA, "デジタル所有権のドメインにだけある規則"),
}
for r in R:
    if r["id"] in CMP:
        verdict, detail = CMP[r["id"]]
        r["ecommerce_msa"] = verdict
        memo = f"2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: {verdict}" + (f" — {detail}" if detail else "")
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"
assert sum(1 for r in R if "ecommerce_msa" in r) == 28

# ---- 2026-12-26 設計者の判断: DB アカウントの権限 3 件は現在のまま採用する。
for r in R:
    if r["id"].startswith("DBA-"):
        memo = "2026-12-26 設計者の判断: 現在のまま採用"
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

# ---- 2026-12-26 設計者の判断: スキーマの制約 7 件は現在のまま採用する。採点の助けになる補足だけを note に足す(規則の文は変えない)。
EXTRA = {"SCH-02": "補足: 制約が止めるのは値の種類だけ。状態の移り変わりの順序(failed → completed など)は DB では止まらず、コードが守る",
         "SCH-05": "補足: 逆向きの行(A→B があるときの B→A)は DB では止まらない"}
for r in R:
    if r["id"].startswith("SCH-"):
        memo = "2026-12-26 設計者の判断: 現在のまま採用" + (f"。{EXTRA[r['id']]}" if r["id"] in EXTRA else "")
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

# ---- 2026-12-26 設計者の判断: 通報の判定 7 件は現在のまま採用する。
for r in R:
    if r["id"].startswith("RPT-"):
        memo = "2026-12-26 設計者の判断: 現在のまま採用"
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

# ---- 2026-12-26 設計者の判断: 定型照会は、旧 LKP-05 を 2 つ(LKP-05 入力の特殊文字 · LKP-07 一致のしかた)に分け、全 7 件を採用する。
for r in R:
    if r["id"].startswith("LKP-"):
        memo = "2026-12-26 設計者の判断: 採用" + ("(旧 LKP-05 を分けたもの)" if r["id"] in ("LKP-05", "LKP-07") else "")
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

# ---- 2026-12-26 設計者の判断: RAG に公開するビュー(VIEW-01 · 02)と決済ゲートウェイの契約(GW-01〜03)は現在のまま採用する。
for r in R:
    if r["id"] in ("VIEW-01", "VIEW-02", "GW-01", "GW-02", "GW-03"):
        memo = "2026-12-26 設計者の判断: 現在のまま採用"
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

# ---- 2026-12-26 設計者の判断: 通報審査アシスト 17 件は現在のまま採用する。
REV_EXTRA = {"REV-10": "補足: モデルへの指示であり、コードが強制するものではない(守られるかを確かめるテストはない)。実際の防御は REV-01 · REV-05 · REV-09",
             "REV-16": "補足: 統計としては最小限。食い違いの向き · 担当者ごと · 判定にかかった時間 · 警告ごとの内訳は出ない(実験 04 で扱う)"}
for r in R:
    if r["id"].startswith("REV-"):
        memo = "2026-12-26 設計者の判断: 現在のまま採用" + (f"。{REV_EXTRA[r['id']]}" if r["id"] in REV_EXTRA else "")
        r["note"] = (r["note"] + " / " + memo) if r.get("note") else memo
        r["review"] = "採用"

out = Path(__file__).resolve().parents[1] / "key" / "rules.draft.jsonl"
out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in R), encoding="utf-8")
print(f"{len(R)} 件 → {out}")

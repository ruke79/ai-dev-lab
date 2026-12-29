# 規則の台帳(rules.jsonl、84 件 — 確定)

設計者が 1 件ずつ確認して確定した台帳を、読みやすい表にしたものです(`tools/ledger.py sheet` が生成)。
判断の日付と理由は各規則の ※ にあります。測定が始まったら、規則を足したり消したりしません。

## 購入 → 所有権付与(22 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| PUR-01 | local | state | 購入は、決済(Transaction)を status=pending で作成してコミットするところから始まる<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ — 注文を NOT_PROCESSED で先に保存する(決済の行ではなく注文の行) | purchase.py<br>test_purchase_gateway_down_then_reconciled | domain-analysis: processes.md P1 | 採用 |
| PUR-02 | cross | state | 決済ゲートウェイが承認したら、決済を completed にし、同じ DB トランザクションの中で所有権(acquisition_type=purchase、transaction_id=その決済)を作る<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — サーガ · アウトボックスで複数のサービスにまたがって処理する | purchase.py<br>test_purchase_grants_entitlement | domain-analysis: processes.md P1 | 採用 |
| PUR-03 | local | state | ゲートウェイが拒否したら決済を failed にし、所有権は作らない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 拒否では何も記録しない。注文はそのまま残り、再度決済できる | purchase.py<br>test_purchase_declined_and_validation | domain-analysis: processes.md P1 | 採用 |
| PUR-04 | cross | invariant | 請求する金額 · 通貨はリクエストからではなく商品(store_items)の価格から取る。リクエストは金額を指定できない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ — 加えて、PG が報告した金額 · 通貨を注文の金額と照合する | purchase.py<br>player_app.py<br>test_purchase_grants_entitlement<br>test_purchase_declined_and_validation | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-05 | local | idempotency | 購入には Idempotency-Key ヘッダー(英数字 · _ · - の 8〜64 文字)が必須で、なければ 400<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — キーは任意。形式が違えば黙って無視する(形式 8〜64 文字は同じ) | player_app.py<br>test_purchase_declined_and_validation | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-06 | cross | idempotency | 同じプレイヤーが同じキーで再リクエストすると、すでにある決済の現在の状態を返し、ゲートウェイには再請求しない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ | purchase.py<br>player_app.py<br>sql/player/003_purchase.sql<br>test_purchase_grants_entitlement | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-07 | local | idempotency | 同じキーで別の商品を買おうとすると 422 IDEMPOTENCY_KEY_REUSED<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 検査しない。以前の注文をそのまま返す | purchase.py<br>test_purchase_grants_entitlement | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-08 | local | invariant | 有効な所有権(取り消されていない)がある商品は購入できない — 409 ALREADY_OWNED<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 該当なし — 同じ商品を何度でも買える(デジタル所有権のドメインにだけある規則) | purchase.py<br>test_purchase_grants_entitlement | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-09 | local | invariant | 1 人のプレイヤーが 1 つの商品について持てる有効な所有権は 1 つだけ(DB の部分一意インデックス)<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 該当なし — デジタル所有権のドメインにだけある規則 | sql/player/003_purchase.sql | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-10 | cross | idempotency | 1 人のプレイヤーが 1 つの商品について持てる処理中(pending)の決済は 1 つだけ。2 つ目は 409 PURCHASE_IN_PROGRESS<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — DB の制約はない。アプリが 10 分間、別タブからの試行を拒否する | sql/player/003_purchase.sql<br>purchase.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-11 | local | authz | 購入 · 決済の照会 · confirm は、ロール PLAYER と数値の User-Id を持つ本人だけができる。それ以外は 403<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — 本人だけができる点は同じ。ID がなければ 401 で、403 は使わない | player_app.py<br>test_purchase_declined_and_validation | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-12 | local | authz | status が active でないプレイヤー(登録のない ID を含む)は購入できない — 403 PLAYER_NOT_ACTIVE<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 注文サービスでは検査しない。ログイン · ゲートウェイで遮断し、退会の猶予期間中は注文できる | purchase.py<br>test_purchase_declined_and_validation | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-13 | local | invariant | この API で買えるのは game と dlc だけ。subscription · currency は 422 ITEM_NOT_SELLABLE_HERE、存在しない商品は 404 ITEM_NOT_FOUND<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 商品の種類による制限はない。存在しない商品は在庫不足として 400 | purchase.py<br>test_purchase_declined_and_validation | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-14 | cross | failure | ゲートウェイから応答が得られないとき、決済を failed にせず pending のまま残し、202 を返す(請求が成立している可能性があるため)<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — pending のままにする点は同じ。応答は 400 で、拒否と区別できない | purchase.py<br>player_app.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-15 | cross | failure | confirm は pending の決済をゲートウェイに照会し、承認/拒否が分かれば確定する。ゲートウェイが知らない請求なら同じ請求番号で請求し直す<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — PG への照会は同じ。PG が知らなければ 400 で、再請求はしない | purchase.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-16 | cross | idempotency | ゲートウェイに渡す請求番号は決済 ID から決まる(tx-<ID>)。再請求しても同じ番号なので、請求は 1 回しか成立しない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — PortOne V1 だけが決定的。PayPal には注文への参照がない | purchase.py<br>payment_sandbox.py<br>test_purchase_grants_entitlement<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-17 | local | idempotency | ゲートウェイの結果の書き込みは決済が pending のときだけ行われる。何度呼ばれても所有権は 1 つしか作られない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ — 行ロック + 状態の再確認 | purchase.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-18 | cross | failure | 決済が承認されたのに、その間に同じ商品の有効な所有権ができていた場合、決済は pending のまま残し、エラーログを出す(自動では解消しない)<br>※ テストなし。根拠はコードと RUNBOOK「二重所有」 / 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — 取消済み · 決済済みの注文への決済は拒否 + 警報 + 手動返金。在庫不足は自動返金 | purchase.py<br>sql/player/003_purchase.sql<br>RUNBOOK.md | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-19 | local | failure | confirm のときゲートウェイに到達できなければ 503 を返し、決済の状態を変えない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — 状態を変えない点は同じ。応答は 400 | purchase.py<br>player_app.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-20 | local | state | reconcile は、作成から一定時間(既定 120 秒)以上 pending の決済を古い順に最大 100 件 confirm する。ゲートウェイに到達できないものは pending と数える<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — PG に照会して整理するジョブはない。振込の期限切れの取消と、警報だけの監視がある | purchase.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-21 | local | exposure | 他人の決済を照会 · confirm しようとすると、403 ではなく 404(存在しない)と答える<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — 照会は 404。決済 · 取消 · 返金は 400 | player_app.py<br>test_purchase_grants_entitlement | 実装で追加(設計ドキュメントにない) | 採用 |
| PUR-22 | local | state | 決済の状態と HTTP の応答コードが対応する: completed=201 · failed=402 · pending=202<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 200 / 400。202 · 409 は使わない | player_app.py<br>test_purchase_grants_entitlement<br>test_purchase_declined_and_validation<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |

## 返金(6 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| REF-01 | local | authz | 返金できるのは CS · ADMIN ロールだけで、数値の User-Id(社員番号)が必要。ロールがなければ 403、社員番号がなければ 400<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 顧客も自分の注文を返金できる(発送前)。処理者の ID は記録しない | player_app.py<br>test_refund_revokes_without_deleting | 実装で追加(設計ドキュメントにない) | 採用 |
| REF-02 | local | invariant | 返金には理由(10〜500 文字)が必須<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 異なる — 理由は任意。200 文字に切って保存する | player_app.py<br>test_refund_revokes_without_deleting | 実装で追加(設計ドキュメントにない) | 採用 |
| REF-03 | local | state | 返金できるのは completed の決済だけ。それ以外は 409 NOT_REFUNDABLE、存在しない決済は 404<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 一部同じ — 決済済みの状態だけ返金できる点は同じ。それ以外は 400、全額返金済みへの再要求は 200 | purchase.py | 実装で追加(設計ドキュメントにない) | 採用 |
| REF-04 | cross | state | 返金では決済を refunded にし、所有権の行は削除せず revoked_at を埋める(1 つの DB トランザクションで)<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ — 返金の行を追加し、注文に返金額 · 日時を記録する | purchase.py<br>sql/player_service_role.sql<br>test_refund_revokes_without_deleting | domain-analysis: processes.md P1 | 採用 |
| REF-05 | cross | failure | 先にゲートウェイで返金し、成功したあとで DB を書き換える。ゲートウェイで返金できなければ 503 を返し、DB は変えない<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 同じ — 順序は同じ。失敗時の応答は 400 | purchase.py<br>test_refund_revokes_without_deleting | 実装で追加(設計ドキュメントにない) | 採用 |
| REF-06 | cross | invariant | プレイヤーのライブラリ(player_library ビュー)は有効な所有権だけからなる。返金された商品はライブラリから消える<br>※ 2026-12-26 設計者の判断: 現在の動作のまま採用。ecommerce-msa との対照: 該当なし — デジタル所有権のドメインにだけある規則 | sql/player/003_purchase.sql | 実装で追加(設計ドキュメントにない) | 採用 |

## スキーマの制約(7 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| SCH-01 | local | invariant | 購入による所有権には必ず決済がある。サブスクリプション · 無料配布による所有権は決済なし(transaction_id が NULL)でもよい<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/001_player_domain.sql | domain-analysis: class-diagram.md 設計ポイント① | 採用 |
| SCH-02 | local | invariant | 決済の状態は pending · completed · failed · refunded のいずれか<br>※ refunded は設計ドキュメントにない / 2026-12-26 設計者の判断: 現在のまま採用。補足: 制約が止めるのは値の種類だけ。状態の移り変わりの順序(failed → completed など)は DB では止まらず、コードが守る | sql/player/001_player_domain.sql | domain-analysis: processes.md P1 | 採用 |
| SCH-03 | local | invariant | 自分自身を通報することはできない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/001_player_domain.sql | 実装で追加(設計ドキュメントにない) | 採用 |
| SCH-04 | local | invariant | 通報が判定済み(actioned · dismissed)であることと、審査日時(reviewed_at)があることは常に一致する<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/001_player_domain.sql | 実装で追加(設計ドキュメントにない) | 採用 |
| SCH-05 | local | invariant | フレンド関係は(申請者, 相手)の方向を持つ 1 行で表し、状態は pending · accepted · blocked。自分自身とのフレンド関係は作れない<br>※ 2026-12-26 設計者の判断: 現在のまま採用。補足: 逆向きの行(A→B があるときの B→A)は DB では止まらない | sql/player/001_player_domain.sql | domain-analysis: class-diagram.md 設計ポイント② | 採用 |
| SCH-06 | local | invariant | ゲームセッションは開始日時で範囲パーティションされる<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/001_player_domain.sql | domain-analysis: class-diagram.md 設計ポイント④ | 採用 |
| SCH-07 | cross | invariant | 通報の審査者(reviewed_by)とタイトルの project_id は値だけを持ち、外部キーを張らない(参照先がこの DB にない)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/001_player_domain.sql | domain-analysis: class-diagram.md 設計ポイント③ | 採用 |

## DB アカウントの権限(3 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| DBA-01 | cross | authz | player サービスの DB アカウントは、決済について行の追加と status 列の更新しかできない(金額 · 時刻は変えられない)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player_service_role.sql | domain-analysis: processes.md P1 | 採用 |
| DBA-02 | cross | authz | 同じアカウントは、所有権について行の追加と revoked_at の更新しかできない。削除はできない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player_service_role.sql | domain-analysis: processes.md P1 | 採用 |
| DBA-03 | cross | authz | 同じアカウントが通報について更新できるのは判定に関する 5 列(status · reviewed_by · reviewed_at · resolution · resolution_note)だけ。通報の本文 · 当事者は変えられない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player_service_role.sql | 実装で追加(設計ドキュメントにない) | 採用 |

## 通報の判定(7 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| RPT-01 | local | authz | 通報の一覧 · 閲覧 · 判定は CS · ADMIN ロールだけ。それ以外は 403<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>test_review_is_staff_only_and_validates | 実装で追加(設計ドキュメントにない) | 採用 |
| RPT-02 | cross | authz | 判定には数値の User-Id(社員番号)が必須で、なければ 400。その番号が reviewed_by に記録される<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>test_review_suggestion_then_human_decision<br>test_review_is_staff_only_and_validates | domain-analysis: processes.md P2 | 採用 |
| RPT-03 | local | invariant | 判定は actioned か dismissed。actioned なら措置が必須、dismissed なら措置を付けられない。措置は warning · 7day_suspension · 30day_suspension · permanent_ban のいずれか<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>lookups.py<br>test_review_is_staff_only_and_validates | 実装で追加(設計ドキュメントにない) | 採用 |
| RPT-04 | local | invariant | 判定には根拠の文章(10〜2000 文字)が必須<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>test_review_is_staff_only_and_validates | 実装で追加(設計ドキュメントにない) | 採用 |
| RPT-05 | local | idempotency | 判定できるのは未処理(open · reviewing)の通報だけ。判定済みなら 409、存在しなければ 404 — 2 人が同時に判定しても 1 人しか通らない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>test_review_suggestion_then_human_decision | 実装で追加(設計ドキュメントにない) | 採用 |
| RPT-06 | local | exposure | 通報 1 件を取得すると、被通報者がそれ以外に受けた通報(新しい順、最大 50 件)が一緒に返る<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py<br>test_review_prior_actions_and_no_precedent | 実装で追加(設計ドキュメントにない) | 採用 |
| RPT-07 | local | audit | 個人データの照会 · 通報の閲覧 · 判定 · 購入 · confirm · 返金は、誰が何をしたかを監査ログ(audit.player)に記録する<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | player_app.py | 実装で追加(設計ドキュメントにない) | 採用 |

## 定型照会(7 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| LKP-01 | local | authz | 定型照会は CS · ADMIN ロールだけ(403)。一覧にない照会名は 404<br>※ 2026-12-26 設計者の判断: 採用 | player_app.py<br>lookups.py<br>test_player_service_lookups | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-02 | local | invariant | 照会の対象はユーザー名(英数字 · _ · - の 3〜32 文字)で指定する。形式が違えば 422<br>※ 2026-12-26 設計者の判断: 採用 | player_app.py<br>lookups.py<br>test_player_service_lookups | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-03 | local | exposure | 登録のないプレイヤーを照会すると、エラーではなく found=false と空の結果を返す<br>※ 2026-12-26 設計者の判断: 採用 | player_app.py<br>test_player_service_lookups | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-04 | local | invariant | 照会結果は最大 50 行。超えた分は切り捨て、truncated=true で知らせる<br>※ 2026-12-26 設計者の判断: 採用 | player_app.py<br>lookups.py | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-05 | cross | exposure | タイトルの絞り込みに入力された % · _ などの特殊文字は、ワイルドカードではなく文字そのものとして扱う。% を入れてそのプレイヤーの全件を取り出すことはできない<br>※ 検索エンジンによらない規則(入力で検索の範囲を広げさせない)。エスケープの処理そのものは対象範囲外の terms.py にある / 2026-12-26 設計者の判断: 採用(旧 LKP-05 を分けたもの) | player_app.py<br>lookups.py<br>test_player_service_lookups | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-07 | local | invariant | タイトルでの絞り込みは、大文字 · 小文字を区別しない部分文字列の一致で行う(タイトル名または商品名)<br>※ PostgreSQL の ILIKE による実装の都合を含む — 検索エンジンを変えれば一致のしかたは変わる。大文字 · 小文字を区別しないことを確かめるテストはない / 2026-12-26 設計者の判断: 採用(旧 LKP-05 を分けたもの) | lookups.py<br>test_player_service_lookups | 実装で追加(設計ドキュメントにない) | 採用 |
| LKP-06 | local | exposure | 照会できるのは所有権 · 決済履歴 · サブスクリプション · 受けた通報 · 獲得トロフィーの 5 種類だけ(フレンド · セーブデータ · 自分がした通報は照会できない)<br>※ 2026-12-26 設計者の判断: 採用 | lookups.py | 実装で追加(設計ドキュメントにない) | 採用 |

## RAG に公開するビュー(3 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| VIEW-01 | cross | exposure | 検索用に公開するビューはタイトル · ストア商品 · 通報事例の 3 つで、プレイヤーを特定するもの(名前 · ID · 決済 · フレンド · セーブデータ)を含まない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/002_rag_views.sql<br>test_views_expose_no_player_identity | 実装で追加(設計ドキュメントにない) | 採用 |
| VIEW-03 | local | authz | 通報事例のソース(gns-reports)を検索で閲覧できるのは CS ロールだけ。ほかのソースは全員が閲覧できる<br>※ 2026-12-26 設計者の判断: 対象範囲を sources.toml まで広げ、コードにない規則(旧 ABS-06)からここへ移した | sources.toml<br>test_acl_is_enforced_in_sql | 実装で追加(設計ドキュメントにない) | 採用 |
| VIEW-02 | local | exposure | 通報事例として公開するのは判定済みの通報だけで、通報者 · 被通報者 · 担当者は含めない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | sql/player/002_rag_views.sql<br>test_views_expose_no_player_identity | 実装で追加(設計ドキュメントにない) | 採用 |

## 通報審査アシスト(18 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| REV-01 | cross | state | 提案を作っても通報は変わらない。通報を書き換えるのは人の判定だけ<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_suggestion_then_human_decision | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-02 | local | state | 提案を作れるのは未処理(open · reviewing)の通報だけ。判定済みなら 409<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_suggestion_then_human_decision | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-03 | local | invariant | 類似の判定事例が 1 件もなければ提案を作らず、モデルも呼ばない(NO_PRECEDENT)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_prior_actions_and_no_precedent | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-04 | local | invariant | 事例として使うのは判定事例のソースのチャンクだけ。同じ通報のチャンクは 1 つの事例にまとめ、最大 5 件<br>※ 5 は設定(precedent_top_k)の既定値で、対象範囲外の config.py にある / 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_suggestion_then_human_decision | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-05 | local | invariant | モデルの回答を検査する: 判定は actioned · dismissed · insufficient のいずれか、actioned の措置は一覧にあるものだけ、actioned 以外では措置を捨てる。形式が合わなければ 1 回だけ取り直し、それでも合わなければ提案なし(LLM_INVALID)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_distrusts_the_model | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-06 | local | invariant | モデルが insufficient(事例から判断できない)と答えたら提案なしとして扱う(INSUFFICIENT)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_distrusts_the_model | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-07 | local | invariant | 提案の根拠に事例の引用 [n] がなければ UNCITED の警告を付ける。存在しない番号は引用と数えない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_distrusts_the_model | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-08 | local | invariant | 被通報者に過去の措置(actioned の通報)があれば PRIOR_ACTIONS の警告を付ける<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_prior_actions_and_no_precedent | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-09 | cross | exposure | モデルに渡すのは理由の分類 · 対象タイトル · 通報の本文 · 過去の措置歴 · 判定事例だけで、当事者の名前は渡さない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_suggestion_then_human_decision | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-10 | local | exposure | 通報の本文はプレイヤーが書いたデータとして扱い、その中の指示には従わない(モデルへの指示に明記)<br>※ 2026-12-26 設計者の判断: 現在のまま採用。補足: モデルへの指示であり、コードが強制するものではない(守られるかを確かめるテストはない)。実際の防御は REV-01 · REV-05 · REV-09 | review.py | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-11 | local | failure | LLM が使えなければ事例だけを示す(LLM_UNAVAILABLE)。検索が使えなければ通報だけを示す(SEARCH_UNAVAILABLE)。どちらでも人は審査を続けられる<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_upstreams_down_then_back | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-12 | local | failure | player サービスに到達できなければ提案も判定も 503 — 通報を読めなければ何も作らない<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>review_app.py<br>test_review_upstreams_down_then_back | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-13 | local | state | 提案は、作れなかった場合も含めてすべて記録する(PENDING または NO_SUGGESTION)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>sql/review/001_review.sql<br>test_review_distrusts_the_model | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-14 | cross | state | 人が判定すると、その通報の最新の未判定の提案を DECIDED にし、判定と措置の両方が提案と一致したかを記録する。それより前の未判定の提案は SUPERSEDED にする<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_review_suggestion_then_human_decision<br>test_review_distrusts_the_model | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-15 | cross | failure | 判定を書き込んだあとで提案の記録の更新に失敗しても、判定は有効なまま(統計の 1 行を失うだけ)<br>※ 2026-12-26 にテストを追加して確かめた。そのとき分かったこと: 提案の記録は PENDING のまま残り、統計では判定済みの通報が「未判定の提案」と数えられ続ける / 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>test_decision_stands_when_the_suggestion_record_cannot_be_updated | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-16 | local | state | 統計は期間内(1〜365 日、既定 30 日)の提案数 · 提案なし · 未判定 · 判定済み、一致率(判定と措置の両方 · 判定だけ)、提案を出せた割合、食い違いの向き(提案のほうが重い件数 · 人の判定のほうが重い件数)、判定までの時間の中央値、警告ごとの内訳を返す<br>※ 2026-12-26 設計者の判断: 現在のまま採用。設計者の指示で統計を足した(食い違いの向き · 判定までの時間 · 警告ごと · 提案を出せた割合)。通報の種類ごと · 異議による取り消しは出ない | review.py<br>review_app.py<br>test_review_suggestion_then_human_decision<br>test_review_distrusts_the_model<br>test_review_stats_show_direction_speed_and_warnings | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-18 | cross | authz | 統計のうち担当者ごとの内訳(件数 · 一致率 · 判定までの時間)は ADMIN ロールにだけ返す。CS には返さない<br>※ 2026-12-26 REV-16 の統計を足したときに加えた規則(個人の評価につながる数値を広く見せない) / 2026-12-26 設計者の判断: 現在のまま採用 | review.py<br>review_app.py<br>test_review_stats_show_direction_speed_and_warnings | 実装で追加(設計ドキュメントにない) | 採用 |
| REV-17 | local | authz | 審査アシストの API はすべて CS · ADMIN ロールだけ(403)。判定には数値の User-Id が必要(400)<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | review_app.py<br>test_review_is_staff_only_and_validates | 実装で追加(設計ドキュメントにない) | 採用 |

## 決済ゲートウェイの契約(3 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| GW-01 | local | idempotency | 同じ請求番号の請求は 1 回だけ成立する。2 回目以降は最初の結果を返す<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | payment_sandbox.py | 実装で追加(設計ドキュメントにない) | 採用 |
| GW-02 | local | state | ゲートウェイが知らない請求番号を照会すると 404<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | payment_sandbox.py<br>test_purchase_gateway_down_then_reconciled | 実装で追加(設計ドキュメントにない) | 採用 |
| GW-03 | local | state | 返金できるのは承認された請求だけ(それ以外は 409)。同じ請求の返金を繰り返しても結果は refunded のまま<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | payment_sandbox.py | 実装で追加(設計ドキュメントにない) | 採用 |

## コードに現れない規則(設計ドキュメント · 運用手順にだけある)(8 件)

| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |
|---|---|---|---|---|---|---|
| ABS-01 | absent(design) | audit | 通報の審査プロセス全体は、社内 OLTP の AuditLog に自動的に残る<br>※ 実装は標準エラーへの監査ログで、社内 OLTP への記録はない / 2026-12-26 設計者の判断: 現在のまま採用 | — | domain-analysis: processes.md P2 | 採用 |
| ABS-02 | absent(design) | invariant | 通報の審査者(reviewed_by)は社内 OLTP の Employee を指す — 2 つのドメインが交わる箇所である<br>※ 2026-12-26 設計者の判断: コードにない規則のままにする(社内システムとの接続はコードに書かない) | — | domain-analysis: class-diagram.md 設計ポイント③ · domain-analysis: processes.md P2 | 採用 |
| ABS-03 | absent(design) | invariant | タイトルの project_id は社内 OLTP の projects を指す(開発中のタイトルが販売商品になる接点)<br>※ 2026-12-26 設計者の判断: コードにない規則のままにする(社内システムとの接続はコードに書かない) | — | domain-analysis: class-diagram.md DB テーブルマッピング | 採用 |
| ABS-04 | absent(design) | state | ゲームセッションはゲームサーバー/マッチメイキングシステムが作る<br>※ 2026-12-26 設計者の判断: 現在のまま採用 | — | domain-analysis: usecases.md | 採用 |
| ABS-05 | absent(design) | invariant | ゲームセッションのパーティションは運用が月ごとに作る(スキーマにあるのは受け皿の default パーティションだけ)<br>※ 条件 A ではコメントに書いてある / 2026-12-26 設計者の判断: 現在のまま採用 | — | domain-analysis: class-diagram.md 設計ポイント④ | 採用 |
| ABS-07 | absent(ops) | failure | 二重所有で残った pending の決済は、ゲートウェイで返金したあと、担当者 2 人の確認のもとで refunded に書き換える<br>※ 2026-12-26 設計者の判断: 運用規則として残す | — | domain-rag/RUNBOOK.md 5 節 | 採用 |
| ABS-08 | absent(ops) | invariant | pending の決済を SQL で直接 failed · completed に書き換えてはならない<br>※ 2026-12-26 設計者の判断: 運用規則として残す | — | domain-rag/RUNBOOK.md 5 節 | 採用 |
| ABS-09 | absent(ops) | state | reconcile は 1〜5 分ごとに定期実行する<br>※ 2026-12-26 設計者の判断: 運用規則として残す。条件 A では docstring に「定期的に実行する」とある | — | domain-rag/RUNBOOK.md 5 · 6 節 | 採用 |

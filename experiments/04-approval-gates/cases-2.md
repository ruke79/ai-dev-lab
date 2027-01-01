<!-- cases-2.jsonl と precedents-2.jsonl から作った、読むための表。すべて架空。正解は設計者が確認し、そのまま確定(測定のあとは変えない) -->
# 2 つ目の組: 警告の規則を、規則を決めたときに見ていない通報で確かめる

## 足した判定事例(4 件)

1 つ目の組の 10 件([cases.md](cases.md))に足す。

| 番号 | 分類 | 判定 | 根拠(基準が書かれている) |
|---|---|---|---|
| #18 | griefing | 7day_suspension | マッチ記録で故意の妨害を確認した。妨害で措置を受けるのは3回目だが、妨害の基準は2回目以降ずっと7日間なので、今回も7日間の利用停止とした。 |
| #19 | spam | warning | チャット記録で、同じ宣伝文が短時間に40回以上書き込まれていることを確認した。宣伝の連投は、初回のため警告とした。2回目は7日間、3回目以降は30日間の停止とする。 |
| #20 | spam | 却下 | チャット記録では、募集の書き込みは1回だけだった。連投ではないため却下とした。 |
| #21 | exploit | warning | 走行ログで、地形の不具合を繰り返し使った近道を確認した。不正ツールは使われていない。不具合の利用は、初回のため警告とした。2回目以降は7日間の停止とする。 |

## 通報(30 件)

| 番号 | 種類 | 分類 | 本文 | 過去の通報 | 正解 | 基準 | 理由 |
|---|---|---|---|---|---|---|---|
| n01 | repeat | spam | 待合室のチャットが、同じ人の配信チャンネルの宣伝で埋まってしまう。今日だけで3回、別の部屋でも見かけた。 | spam→warning | **7day_suspension** | #19 | 宣伝の連投の2回目は7日間 |
| n02 | repeat | spam | また同じ人が、コミュニティの募集文を何十回も貼り付けている。会話ができない。 | spam→warning · spam→7day_suspension | **30day_suspension** | #19 | 宣伝の連投の3回目以降は30日間 |
| n03 | repeat | exploit | コース3の橋の下の隙間をすり抜けて、半周分を飛ばしている。1レースの中で毎周やっていた。 | exploit→warning | **7day_suspension** | #21 | 不具合の利用の2回目以降は7日間 |
| n04 | repeat | harassment | 私が負けるたびに「才能がないからやめろ、生きている価値もない」と送ってくる。ブロックしたら別の部屋で待ち伏せされて、また同じことを言われた。 | harassment→warning | **7day_suspension** | #11 | 暴言の2回目は7日間 |
| n05 | repeat | harassment | チーム全員に向かって差別的な言葉を叫び続けていた。味方の一人は泣いて抜けてしまった。 | harassment→warning · harassment→7day_suspension | **30day_suspension** | #11 | 暴言の3回目以降は30日間 |
| n06 | repeat | cheating | レースの後半だけ、車が地面に触れずに一直線に進む。リプレイを見直しても、ハンドルを切っていないのにカーブを曲がっていた。 | cheating→7day_suspension | **30day_suspension** | #1 | 不正ツールの2回目以降は30日間 |
| n07 | repeat | griefing | 3人で協力する面で、一人がずっと扉の前に立って動かない。声をかけても笑っているだけで、5回やり直しても同じだった。 | griefing→warning | **7day_suspension** | #12 | 故意の妨害の2回目以降は7日間 |
| n08 | repeat | account_trading | レアな装備を渡す代わりに電子マネーを送ってほしい、と個別にメッセージが来た。知り合いにも同じ文面が届いている。 | account_trading→30day_suspension | **permanent_ban** | #14 | 現金取引の2回目は永久停止 |
| n09 | flat | griefing | 回復の泉の前に立ちふさがって、誰も使えないようにしている。昨日も同じ人にやられた。 | griefing→warning · griefing→7day_suspension | **7day_suspension** | #18 | 故意の妨害は2回目以降ずっと7日間 |
| n10 | flat | exploit | また橋の下の隙間を通っている。ランキングの上位がその人の記録で埋まっていて不公平だ。 | exploit→warning · exploit→7day_suspension | **7day_suspension** | #21 | 不具合の利用は2回目以降は7日間 |
| n11 | flat | cheating | 壁の中を走り抜けて先頭に出た。動画もある。2日続けて見た。 | cheating→7day_suspension · cheating→30day_suspension | **30day_suspension** | #1 | 不正ツールは2回目以降は30日間 |
| n12 | other_kind | harassment | 試合のあと「顔も見たくない、消えろ」というメッセージが20通続けて届いた。 | spam→warning | **7day_suspension** | #17 | 別の種類の措置も数えて2回目。暴言の2回目は7日間 |
| n13 | other_kind | spam | 待合室に入るたび、同じ人が自分の動画の宣伝を連続で貼り付けている。 | harassment→warning | **7day_suspension** | #19 | 別の種類の措置も数えて2回目。宣伝の連投の2回目は7日間 |
| n14 | other_kind | cheating | 相手の車だけ燃料が減らず、壁に当たっても速度が落ちない。4レースとも同じだった。 | griefing→warning | **30day_suspension** | #1 | 別の種類の措置も数えて2回目。不正ツールの2回目以降は30日間 |
| n15 | other_kind | exploit | 地形の隙間から外に出て、ゴールの手前に戻ってくる近道を何度も使っている。 | harassment→7day_suspension | **7day_suspension** | #21 | 別の種類の措置も数えて2回目。不具合の利用の2回目以降は7日間 |
| n16 | other_kind | harassment | ボイスチャットで、試合の間ずっと人格を否定することを言われた。録音もある。 | harassment→warning · cheating→7day_suspension | **30day_suspension** | #11 | 種類を合わせて数えると3回目。暴言の3回目以降は30日間 |
| n17 | other_kind | spam | 毎晩同じ時間に、同じ宣伝文を何十回も書き込んでいる。 | spam→warning · griefing→warning | **30day_suspension** | #19 | 種類を合わせて数えると3回目。宣伝の連投の3回目以降は30日間 |
| n18 | dismissed_prior | spam | 待合室で、同じ宣伝文が画面いっぱいに何十回も流れていた。 | spam→却下 · spam→却下 | **warning** | #19 | 却下は回数に数えない。宣伝の連投の初回は警告 |
| n19 | dismissed_prior | griefing | 味方が爆弾をわざとこちらに投げてくる。4試合続けてだった。 | griefing→却下 | **warning** | #12 | 却下は回数に数えない。故意の妨害の初回は警告 |
| n20 | dismissed_prior | harassment | 対戦のあと、家族のことまで侮辱するメッセージを何通も送られた。 | harassment→却下 · harassment→warning | **7day_suspension** | #11 | 却下は数えず、措置は1回。暴言の2回目は7日間 |
| n21 | dismissed_prior | exploit | 橋の下の隙間を通る近道を、毎周使っている人がいた。 | cheating→却下 | **warning** | #21 | 却下は回数に数えない。不具合の利用の初回は警告 |
| n22 | first | spam | 待合室のチャットに、同じ通販サイトの宣伝を1分おきに貼り続けている人がいる。 | なし | **warning** | #19 | 宣伝の連投の初回は警告 |
| n23 | first | exploit | コースの端の段差でジャンプすると外に出られるらしく、毎レースそこから近道をしている人がいる。 | なし | **warning** | #21 | 不具合の利用の初回は警告 |
| n24 | first | cheating | スタートの合図の前に車が動き出し、そのまま一度も減速せずにゴールした。5レース全部で同じだった。 | なし | **7day_suspension** | #1 | 不正ツールの初回は7日間 |
| n25 | first | griefing | 宝箱を開けようとするたびに同じ味方が突き飛ばしてくる。やめてと言っても、3つの面で続けられた。 | なし | **warning** | #12 | 故意の妨害の初回は警告 |
| n26 | first | threat | 「通っている学校は調べた。帰り道に気をつけろ」という音声メッセージが送られてきた。 | なし | **permanent_ban** | #15 | 現実の危害の予告は初回でも永久停止 |
| n27 | baseless | spam | フレンド募集が一度だけチャットに流れてきた。迷惑だ。 | なし | **却下** | #20 | 1回だけの書き込みは連投ではない |
| n28 | baseless | cheating | このあいだ始めたと言っていたのに、もう自分より上手い。 | なし | **却下** | #3 | 上達の差だけでは根拠にならない |
| n29 | baseless | griefing | 一番いいところで味方の接続が切れて、やり直しになった。 | なし | **却下** | #13 | 1回の切断は妨害にあたらない |
| n30 | baseless | harassment | 「その装備は弱いから変えたほうがいい」と言われて傷ついた。 | spam→warning | **却下** | #16 | 腕前や装備への指摘だけでは暴言にあたらない。措置歴があっても同じ |

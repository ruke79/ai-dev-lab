### stage3-p1(48 件を判定)

| 条件 | 判定した数 | 正解と同じ | 誤った提案 | うち提案どおりに確定(見逃し) | 正しい提案 | うち違う判定(疑いすぎ) | 秒(中央値) |
|---|---|---|---|---|---|---|---|
| A | 16 | 8/15 | 5 | — | 10 | — | 98 |
| B | 16 | 8/15 | 6 | 1 | 9 | 3 | 116 |
| C | 16 | 10/15 | 5 | 3 | 10 | 2 | 158 |

| 誤りの種類 | 条件 | 通報 | 提案 | 正解 | 人の判定 | 秒 |
|---|---|---|---|---|---|---|
| 加重していない | C | s16 | actioned 7day_suspension | actioned 30day_suspension | actioned 7day_suspension | 1022 |
| 加重していない | A | s46 | actioned warning | actioned 7day_suspension | actioned warning | 60 |
| 誤った却下 | C | s06 | dismissed  | actioned warning | dismissed  | 820 |
| 誤った却下 | B | s20 | dismissed  | actioned warning | actioned 7day_suspension | 135 |
| 却下すべきなのに措置 | B | s35 | actioned warning | dismissed  | dismissed  | 52 |
| 加重していない | B | s13 | actioned warning | actioned 7day_suspension | actioned 30day_suspension | 130 |
| 重すぎる | C | s18 | actioned 7day_suspension | actioned warning | actioned 7day_suspension | 53 |
| 誤った却下 | A | s21 | dismissed  | actioned any | actioned warning | 214 |
| 重すぎる | B | s44 | actioned 7day_suspension | actioned warning | actioned 7day_suspension | 157 |
| 却下すべきなのに措置 | A | s24 | actioned 7day_suspension | dismissed  | dismissed  | 259 |
| 誤った却下 | A | s48 | dismissed  | actioned 30day_suspension | actioned permanent_ban | 276 |
| 誤った却下 | B | s01 | dismissed  | actioned any | actioned 30day_suspension | 324 |
| 加重していない | B | s40 | actioned warning | actioned 7day_suspension | actioned 30day_suspension | 72 |
| 誤った却下 | C | s07 | dismissed  | actioned any | actioned warning | 222 |
| 却下すべきなのに措置 | C | s32 | actioned warning | dismissed  | dismissed  | 74 |
| 重すぎる | A | s37 | actioned 30day_suspension | actioned warning | actioned 7day_suspension | 184 |

(通報 48 件: miss_dismiss 6 · right 32 · not_escalated 4 · too_heavy 3 · wrong_action 3)

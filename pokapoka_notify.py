#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
「ぽかぽか日和」メール通知（雨割りと同じ配信先8名／テスト時は TEST_RECIPIENT のみ）

  ・配信条件に該当した日だけ送信（該当なしの日は送信しない）
  ・判定エラー／データなし／天気を判別できなかった場合は「要確認」メールを送信
  ・環境変数 POKAPOKA_TEST=1 の場合は、該当の有無にかかわらず
    判定内容つきのテストメールを送信する（配信先は TEST_RECIPIENT）
"""
import json
import os
import sys

from email_notify import get_recipients, send_email

RESULT_PATH = "pokapoka_result.json"


def _table(result: dict) -> str:
    lines = ["【参考：対象時間帯の予報値】"]
    for c in result.get("checked", []):
        lines.append(f"  {c['hour']}時台: 天気={c.get('weather')} / 気温={c.get('temp_c')}℃")
    return "\n".join(lines)


def main() -> int:
    recipients = get_recipients()
    test_mode = os.environ.get("POKAPOKA_TEST") == "1"
    print(f"[INFO] 配信先: {', '.join(recipients)} / テストモード: {test_mode}")

    with open(RESULT_PATH, encoding="utf-8") as f:
        result = json.load(f)
    status = result.get("status")
    target = result.get("target_date", "")
    print(f"[INFO] status: {status}")

    if status != "ok":
        detail = {
            "no_data": "対象時間帯のデータを取得できませんでした（no_data）。",
            "weather_unknown": "天気アイコンから天気を判別できませんでした（weather_unknown）。",
        }.get(status, f"判定処理でエラーが発生しました（{status}）。\n{result.get('message', '')}")
        body = (f"【対象日】{target}\n\n{detail}\n\n"
                "自動判定が完了しなかったため、必要に応じてウェザーニュースの予報を"
                "手動でご確認ください。\n（11:59頃と12:30頃の2回、自動で再試行します。）\n\n"
                "※本メールはGitHub Actionsによる自動送信です。")
        send_email(("【テスト】" if test_mode else "") + "【要確認】ぽかぽか日和の自動判定でエラーが発生しました",
                   body, recipients)
        print("[INFO] 要確認メールを送信しました。")
        return 0

    applicable = result.get("applicable")
    if not applicable and not test_mode:
        print("[INFO] 該当なしのため、メール送信はスキップします。")
        return 0

    head = (f"【対象日】{target}\n\n"
            "ウェザーニュースの予報に基づき、「翌日8時〜14時の間に、天気が晴れ（快晴を含む）"
            "かつ気温10℃以上の予報が1時間以上」の条件を満たしたため、"
            "「ぽかぽか日和」の配信対象日です。\n" if applicable else
            f"【対象日】{target}\n\n【テスト】今回の実データでは条件に該当しませんでした"
            "（配信対象外）。以下は配信時の文面イメージです。\n")
    body = (head + "\n---- 配信文言（LINE・HP等に転用する場合はこのままお使いください） ----\n"
            + result.get("message", "") + "\n"
            "--------------------------------------------------------------\n\n"
            + _table(result) + "\n\n※本メールはGitHub Actionsによる自動判定・自動送信です。")
    subject = (f"【ぽかぽか日和】{target} 「冬こそ南筑波」配信対象日です" if applicable
               else f"【テスト】ぽかぽか日和 判定結果（該当なし）{target}")
    if test_mode and applicable:
        subject = "【テスト】" + subject
    send_email(subject, body, recipients)
    print("[INFO] メール送信が完了しました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

from typing import NamedTuple

from .mer import score_text
from .phon import homophone, norm_pinyin

HOMOPHONES = [
    ("字形", "執行"),
    ("函素", "函數"),
    ("深沉", "生成"),
    ("牛成", "流程"),
]

NOT_HOMOPHONES = [
    ("飼料", "資料"),
    ("便宜", "編譯"),
    ("意外", "例外"),
    ("決定", "設定"),
    ("零件", "物件"),
    ("回選", "迴圈"),
    ("模具", "模組"),
    ("選購", "宣告"),
    ("所以", "索引"),
    ("記憶", "記憶體"),
]


class MerCase(NamedTuple):
    description: str
    reference: str
    transcript: str
    errors: int
    bucket: str | None
    zh_terms: tuple[str, ...] = ()


MER_CASES = [
    MerCase("完全相同", "今天要講資料庫", "今天要講資料庫", 0, None),
    MerCase("簡繁只是字形差異", "請把檔案傳給我", "请把档案传给我", 0, None),
    MerCase("「著」與「着」只是字形差異", "他一直看著我", "他一直看着我", 0, None),
    MerCase("語助詞兩邊都濾掉", "嗯，對啊，就這樣", "對啊就這樣", 0, None),
    MerCase("全形英文", "打開 Docker 之後", "打開 Ｄｏｃｋｅｒ 之後", 0, None),
    MerCase("標點不計分", "好，接下來。", "好接下來", 0, None),
    MerCase("個位數字寫法", "Python 3 的版本", "Python 三 的版本", 0, None),
    MerCase("逐字母縮寫", "用 SQL 查詢", "用 S Q L 查詢", 0, None),
    MerCase("[聽不清] 不計分", "我們先把 [聽不清] 關掉", "我們先把那個關掉", 0, None),
    MerCase("術語拼錯", "把 Docker 重開", "把 doctor 重開", 1, "術語拼寫"),
    MerCase("英文術語變中文", "開 Zoom 會議", "開祖母會議", 2, "跨語言術語"),
    MerCase("口音同音字", "這一步要先執行", "這一步要先字形", 2, "口音同音"),
    MerCase("中文用詞被換掉", "預設值是零", "默認值是零", 2, "中文術語", ("預設",)),
    MerCase("整句漏掉", "等一下再上傳", "", 6, "漏字"),
    MerCase("平假名每字 1 個 token", "ありがとうございます", "ありがとございます", 1, "漏字"),
    MerCase("片假名與長音「ー」每字 1 個 token", "コーヒーを飲みます", "コヒーを飲みます", 1, "漏字"),
    MerCase("半形片假名", "コーヒーを飲みます", "ｺｰﾋｰを飲みます", 0, None),
    MerCase("漢字假名混寫", "今日は天気がいいですね", "今日わ天気がいいですね", 1, None),
    MerCase("「々」也是 1 個 token", "人々が集まる", "人が集まる", 1, "漏字"),
    MerCase("漢字與假名的寫法不同照算錯", "ありがとう", "有難う", 4, None),
    MerCase("括號標註的非語言聲不計分", "そうだね、また明日", "（笑）そうだね[笑]、また明日【拍手】",
            0, None),
    MerCase("中文的非語言聲標註也不計分", "我們開始吧", "[掌聲]我們開始吧（笑）", 0, None),
]


def run() -> bool:
    ok = True
    for title, pairs, expected in (("應判為同音", HOMOPHONES, True),
                                   ("\n應擋掉", NOT_HOMOPHONES, False)):
        print(title)
        for a, b in pairs:
            good = homophone(a, b) == expected
            ok &= good
            print(f"  {'PASS' if good else 'FAIL'}  {a} ({'-'.join(norm_pinyin(a))})"
                  f"  vs  {b} ({'-'.join(norm_pinyin(b))})")

    print("\n錯字率的正規化與錯誤分類")
    for case in MER_CASES:
        score = score_text(case.reference, case.transcript, case.zh_terms)
        good = (score.errors == case.errors
                and (case.bucket is None or case.bucket in score.buckets))
        ok &= good
        print(f"  {'PASS' if good else 'FAIL'}  {case.description}：錯誤 {score.errors}"
              f"（期望 {case.errors}）分類 {score.buckets or '—'}"
              + (f"（期望含 {case.bucket}）" if case.bucket else ""))
    print(f"\n整體：{'PASS' if ok else 'FAIL'}")
    return ok

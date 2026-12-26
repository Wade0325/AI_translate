"""會議（#421、ADR 0014～0016）：把轉好的逐字稿整理成會議紀錄。

- :mod:`~app.meetings.items`：會議紀錄的一項、它的出處，以及存進資料庫的固定字串
- :mod:`~app.meetings.transcript`：要整理的逐字稿：片段編號、參加的人的代號、用什麼語言寫、怎麼切
- :mod:`~app.meetings.prompts`：每一步怎麼問語言模型，以及它要照著寫的格式
- :mod:`~app.meetings.merging`：語言模型寫的換成項目：片段編號對回片段、名字換成代號、重複的合成一項
- :mod:`~app.meetings.organizer`：整理一次的流程
- :mod:`~app.meetings.view`：畫面看到的一場會議

語言模型只回片段編號與代號；原話、說話者與時間都由程式從片段填。會議的內容不進日誌：這裡的日誌只寫編號、數量、
時間與結果。
"""

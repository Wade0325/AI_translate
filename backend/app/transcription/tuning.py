"""轉錄流程的調校設定（#399）：去靜音、切段、掉尾與接續的門檻。

:class:`app.core.config.Settings` 繼承這些欄位，讀法和其他設定相同（環境變數 > .env 檔案 > 預設值），
程式照舊從 ``get_settings()`` 讀。
"""

from pydantic_settings import BaseSettings


class TranscriptionTuning(BaseSettings):
    """決定轉錄流程怎麼切、怎麼接的設定；設定檔的位置與讀法由 ``Settings`` 決定。"""

    # 語音佔比 >= 此閾值（預設 0.9）時跳過去靜音，直接用原檔轉錄；
    # 空白超過 10%（語音佔比 < 90%）才執行去靜音。不去靜音的模型（本機的模型，#95）只用它決定
    # 切點：低於閾值切在靜音的正中間，否則由 Silero 找
    vad_speech_ratio_skip_threshold: float = 0.90
    # 去靜音之後（或跳過去靜音時的原檔）仍超過此時長（秒）的音檔，
    # 轉錄前先在最接近中點的靜音處切成兩段，遞迴直到每段低於閾值；0 = 停用。
    # 適用 Gemini 與 Local 的 vibevoice-qwen3-asr；MOSS 模型改看下一個設定
    long_audio_split_threshold_seconds: float = 900.0
    # Local 的 MOSS 模型（moss-align / moss-qwen3-asr）的切段門檻：MOSS 單次可吃約
    # 90 分鐘、整檔一次分離說話者編號才會一致；用顯卡時實際值再依顯卡容量與上下文上限下修
    # （見 transcription/local/moss.py），用 CPU 時固定 5 分鐘（ADR 0013）；0 = 停用切段
    local_moss_single_pass_max_seconds: float = 4200.0
    # 掉尾（#257）：一段送去轉錄的音檔，最後一個片段結束之後扣掉去靜音找到的靜音，還有這麼多秒的
    # 聲音，就在任務上記下可能掉尾的起點，畫面寫「從 mm:ss 起可能沒有轉錄到」。去靜音只看音量，片尾
    # 音樂與環境音也算聲音，Gemini 的最後一行也常沒有結束時間，所以留一分鐘的餘裕；MOSS 提早停下時
    # 少的是約 16k token 之後的全部（#94）
    tail_loss_min_seconds: float = 60.0
    # 轉接器回報輸出被截斷（例如本機的 MOSS 用完生成預算，#326）時改用這個門檻：模型是說到一半被切斷
    # 的，擔保點之後幾乎一定還有沒轉到的話，上一項的一分鐘餘裕會漏掉結尾的幾十秒。只濾掉零星的雜音。
    # MOSS 最後幾段只有說話者標籤時（#325）也回報擔保點，但不是截斷，照樣看上一項
    tail_loss_truncated_min_seconds: float = 1.0
    # 接續（#94）：模型能力允許接續的模型（本機的 MOSS）在分段轉錄的某一段可能掉尾時（照上一項的規則），
    # 從停下的地方往前重疊這麼多秒再轉錄一次並接回；重疊的部分用來去掉重複的片段、配對說話者編號
    continuation_overlap_seconds: float = 120.0
    # 每次接續至少要往後推進這麼多秒，不然算卡住、放棄接續，改用掉尾的提示告訴使用者
    continuation_min_progress_seconds: float = 60.0
    # 一段最多接續幾次，用完仍沒有轉到結尾時放棄
    continuation_max_attempts: int = 4

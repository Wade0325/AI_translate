from pydantic_settings import BaseSettings


class TranscriptionTuning(BaseSettings):
    vad_speech_ratio_skip_threshold: float = 0.90
    long_audio_split_threshold_seconds: float = 900.0
    local_moss_single_pass_max_seconds: float = 4200.0
    tail_loss_min_seconds: float = 60.0
    tail_loss_truncated_min_seconds: float = 1.0
    continuation_overlap_seconds: float = 120.0
    continuation_min_progress_seconds: float = 60.0
    continuation_max_attempts: int = 4

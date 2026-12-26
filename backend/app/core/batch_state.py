from enum import StrEnum


class BatchState(StrEnum):
    UPLOADING = "UPLOADING"
    POLLING = "POLLING"
    RECOVERING = "RECOVERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RETRIEVED = "RETRIEVED"


ALLOWED_FROM: dict[BatchState, frozenset[BatchState]] = {
    BatchState.POLLING: frozenset({BatchState.UPLOADING, BatchState.RECOVERING,
                                   BatchState.RETRIEVED}),
    BatchState.RECOVERING: frozenset({BatchState.POLLING, BatchState.FAILED, BatchState.RECOVERING,
                                      BatchState.RETRIEVED}),
    BatchState.COMPLETED: frozenset({BatchState.POLLING, BatchState.RECOVERING,
                                     BatchState.RETRIEVED}),
    BatchState.FAILED: frozenset({BatchState.UPLOADING, BatchState.POLLING, BatchState.RECOVERING,
                                  BatchState.RETRIEVED}),
    BatchState.RETRIEVED: frozenset(BatchState),
}

IN_PROGRESS = frozenset({BatchState.UPLOADING, BatchState.POLLING, BatchState.RECOVERING})

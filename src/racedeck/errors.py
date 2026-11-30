"""統一錯誤類型及對應 exit code。"""


class RaceDeckError(Exception):
    """可預期的使用／輸入錯誤（exit 1）。"""

    exit_code = 1


class MissingDataError(RaceDeckError):
    """缺少必要資料；訊息以 [MISSING DATA: ...] 開頭。"""

    def __init__(self, field: str, workaround: str = ""):
        msg = f"[MISSING DATA: {field}]"
        if workaround:
            msg += f" → {workaround}"
        super().__init__(msg)


class IntegrityError(RaceDeckError):
    """不可變或完整性違規（exit 3）。"""

    exit_code = 3


class SnapshotImmutableError(IntegrityError):
    pass


class ModuleDisabledError(RaceDeckError):
    pass

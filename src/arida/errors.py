from __future__ import annotations


class AridaError(Exception):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": str(self), "details": self.details}


def command_error(stderr: str, returncode: int) -> AridaError:
    lower = stderr.lower()
    code = "COMMAND_FAILED"
    for text, category in [
        ("unauthorized", "DEVICE_UNAUTHORIZED"),
        ("offline", "DEVICE_OFFLINE"),
        ("not found", "NOT_FOUND"),
        ("permission denied", "PERMISSION_DENIED"),
        ("more than one", "AMBIGUOUS_DEVICE"),
    ]:
        if text in lower:
            code = category
            break
    return AridaError(
        code, stderr.strip() or f"Command exited with {returncode}", exit_code=returncode
    )

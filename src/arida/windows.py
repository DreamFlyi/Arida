"""Own native helper processes without affecting the shared ADB server."""

import os


class ProcessJob:
    def __init__(self, pid: int):
        self.handle = None
        if os.name != "nt":
            return
        import win32api
        import win32job

        handle = win32job.CreateJobObject(None, "")
        try:
            info = win32job.QueryInformationJobObject(
                handle, win32job.JobObjectExtendedLimitInformation
            )
            info["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                handle, win32job.JobObjectExtendedLimitInformation, info
            )
            process = win32api.OpenProcess(0x0100 | 0x0001, False, pid)
            try:
                win32job.AssignProcessToJobObject(handle, process)
            finally:
                win32api.CloseHandle(process)
            self.handle = handle
        except BaseException:
            win32api.CloseHandle(handle)
            raise

    def close(self):
        if self.handle is not None:
            import win32api

            win32api.CloseHandle(self.handle)
            self.handle = None

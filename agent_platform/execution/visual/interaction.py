"""Controller-only prompts. A model can request a decision or test OTP, never an API key."""

import asyncio
import os
import re
import sys
from contextlib import contextmanager


@contextmanager
def keyboard():
    if os.name == "nt":
        import msvcrt

        yield lambda: msvcrt.getwch() if msvcrt.kbhit() else None
    else:
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        previous = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            yield lambda: os.read(fd, 1).decode("ascii", "ignore") if select.select([fd], [], [], 0)[0] else None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)


async def hidden_input(prompt, seconds=75):
    """Read an ASCII key, code or choice without echo. Cancellation restores the terminal."""
    if not sys.stdin.isatty():
        return ""
    print(prompt, end=" ", flush=True)
    deadline = asyncio.get_running_loop().time() + seconds
    result = ""
    try:
        with keyboard() as read:
            while asyncio.get_running_loop().time() < deadline:
                char = read()
                if char is None:
                    await asyncio.sleep(.05)
                elif char in ("\r", "\n"):
                    return result
                elif char in ("\x1b", "\x03", "\x04", ""):
                    return ""
                elif char in ("\b", "\x7f"):
                    result = result[:-1]
                elif char.isascii() and char.isprintable() and len(result) < 512:
                    result += char
    finally:
        print(flush=True)
    return ""


async def consult(model, action, case_id, frame, note):
    if not model.interactive:
        return None
    print(f"[{case_id}] 请先查看本地截图 {frame}", flush=True)
    if action == "otp":
        code = await hidden_input("仅输入沙箱测试账号的 4–8 位数字验证码，回车跳过")
        return code if re.fullmatch("[0-9]{4,8}", code) else None
    question = "".join(char for char in note if char.isprintable())
    print(f"[模型提问] {question}", flush=True)
    answer = await hidden_input("仅回复 y 或 n，回车跳过。不要输入其他信息")
    return {"y": "yes", "n": "no"}.get(answer.lower())

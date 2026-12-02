# -*- coding: utf-8 -*-
"""首次运行：创建独立环境 .venv、安装依赖，然后启动。只用标准库，Python 3.9+ 即可。"""
import os
import sys
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(HERE, ".venv")
READY = os.path.join(VENV, ".ready")
IS_WIN = os.name == "nt"
VPY = os.path.join(VENV, "Scripts" if IS_WIN else "bin", "python.exe" if IS_WIN else "python")
REQUIRED = [("pillow", "PIL"), ("numpy", "numpy")]
OPTIONAL = [("pillow-heif", "pillow_heif", "iPhone 的 HEIC 照片"),
            ("rawpy", "rawpy", "RAW 相机原片"),
            ("opencv-python-headless", "cv2", "视频/Live 预览")]


def say(msg):
    print(msg, flush=True)


def quiet(cmd):
    return subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def venv_ok():
    return os.path.exists(VPY) and quiet([VPY, "-c", "import sys"])


def make_venv():
    shutil.rmtree(VENV, ignore_errors=True)
    say("首次运行：正在创建独立运行环境（只需一次）…")
    if subprocess.call([sys.executable, "-m", "venv", VENV]) == 0 and venv_ok():
        return True
    shutil.rmtree(VENV, ignore_errors=True)
    uv = shutil.which("uv")
    if uv:
        say("改用 uv 创建环境…")
        if subprocess.call([uv, "venv", VENV, "--python", sys.executable]) == 0 and venv_ok():
            return True
    return False


def installer():
    if quiet([VPY, "-m", "pip", "--version"]):
        return lambda pkgs: subprocess.call([VPY, "-m", "pip", "install", "--disable-pip-version-check"] + pkgs) == 0
    uv = shutil.which("uv")
    if uv:
        return lambda pkgs: subprocess.call([uv, "pip", "install", "--python", VPY] + pkgs) == 0
    if quiet([VPY, "-m", "ensurepip", "--upgrade"]):
        return installer()
    return None


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if not (venv_ok() and os.path.exists(READY)):
        if not venv_ok() and not make_venv():
            say("\n[错误] 无法创建运行环境。")
            say("请安装完整的 Python 3.9 或更新版本：https://www.python.org/downloads/")
            say("（Linux 用户请先执行：sudo apt install python3-venv python3-pip）")
            return 1
        install = installer()
        if install is None:
            say("\n[错误] 这个环境没有 pip，也没有找到 uv。请安装完整的 Python（python.org）。")
            return 1
        missing = [p for p, m in REQUIRED if not quiet([VPY, "-c", "import " + m])]
        if missing:
            say("正在安装必需组件：%s（需要联网，请稍候）…" % " ".join(missing))
            if not install(missing):
                say("\n[错误] 安装失败。请检查网络后重新运行。")
                return 1
        for pkg, mod, what in OPTIONAL:
            if not quiet([VPY, "-c", "import " + mod]):
                say("正在安装 %s（用于%s）…" % (pkg, what))
                if not install([pkg]):
                    say("  [提示] %s 安装失败，已跳过：%s 将无法预览，其他功能不受影响。" % (pkg, what))
        open(READY, "w").write("ok")
    return subprocess.call([VPY, os.path.join(HERE, "app.py")] + sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())

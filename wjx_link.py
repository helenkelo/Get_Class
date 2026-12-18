"""从微信分享文本提取问卷星原链接，不打开或提交表单。"""
import argparse
import html
import re
from urllib.parse import unquote
from form_automation.safety import validate_form_url, SafetyError


def extract(text):
    urls = set()
    for part in re.split(r"[\s<>「」【】]+", html.unescape(text)):
        if "https%3a" in part.casefold() and "https://" not in part:
            part = unquote(part)
        for url in re.findall(r"https://[^\s<>\"'，。；）】]+", part):
            url = url.rstrip(").,;")
            try:
                validate_form_url("wjx", url)
            except SafetyError:
                continue
            urls.add(url)
    if len(urls) > 1:
        raise SystemExit("检测到多条问卷，请只复制目标问卷的分享内容。")
    return next(iter(urls), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("share", nargs="?", help="微信分享文字或问卷星网址")
    parser.add_argument("--clipboard", action="store_true", help="读取一次当前剪贴板中的文本")
    args = parser.parse_args()
    text = args.share or ""
    if args.clipboard:
        import tkinter as tk
        window = tk.Tk()
        window.withdraw()
        try:
            text = window.clipboard_get()
        except tk.TclError:
            parser.error("剪贴板没有文本")
        finally:
            window.destroy()
    if not text:
        text = input("请粘贴微信分享文本或网页链接：")
    url = extract(text)
    if not url and re.search(r"#小程序://问卷星/[\w-]+", text):
        print("这是微信小程序短码。请在微信中打开对应问卷，使用问卷的复制链接或浏览器打开功能。")
        try:
            url = extract(input("请粘贴该问卷的 HTTPS 分享链接："))
        except EOFError:
            pass
    if not url:
        parser.error("未找到可核实的问卷星网页链接。若小程序不提供网页入口，请向发布者索取。")
    print(url)


if __name__ == "__main__":
    main()

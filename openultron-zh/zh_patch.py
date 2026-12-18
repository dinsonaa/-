"""OpenUltron 繁體中文化修改（可重複執行，已改過會自動跳過）。

用法: python zh_patch.py D:\\OpenUltron

修改內容:
- 桌面語音辨識改用中文 (ULTRON_STT_LANGUAGE，預設 zh)
- 中文句子也會唸出來、依中文標點分句
- 中文的回音判斷、打斷、「停」等指令
- 回覆一律繁體中文 (系統提示)
- HUD 視窗新增「中文（台灣）」並設為預設
- 一律用 Chrome 開，並關閉自動翻譯
喚醒詞仍為英文 "Ultron"。原檔會備份為 *.bak-zh。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

MARKER = "OpenUltron-zh patch"

DESKTOP = [
    # 1. 喚醒詞前綴: 中文辨識可能把 Ultron 寫成「奧創」
    (
        '_ULTRON = r"(ultron|',
        f'# {MARKER}\n_ULTRON = r"(奧創|奥创|歐創|奧聰|ultron|',
        "wake spellings",
    ),
    # 2. 停止指令 / 幻聽
    (
        "cancel|ruko|bas|chup)\\b\\W*$\", re.I",
        "cancel|ruko|bas|chup|停|停止|停下|閉嘴|安靜|取消|夠了|別說了)\\W*$\", re.I",
        "stop words",
    ),
    (
        'r"^\\W*(thank you|thanks for watching|you|bye|\\.+|okay)\\W*$", re.I',
        'r"^\\W*(thank you|thanks for watching|you|bye|\\.+|okay|謝謝觀看|謝謝收看|謝謝大家|'
        '字幕由.*提供|請不吝點贊.*|明鏡與點點欄目.*|訂閱.*頻道.*)\\W*$", re.I',
        "hallucinations",
    ),
    # 3. 辨識提示改繁體中文 (讓 Whisper 輸出繁體)
    (
        '_STT_HINTS = "Ultron, bug bounty',
        '_STT_HINTS_ZH = "以下是繁體中文的句子。Ultron，提醒我，行事曆，天氣，Gmail，YouTube，Chrome，打開，關閉。"\n'
        '_STT_HINTS = "Ultron, bug bounty',
        "zh hints",
    ),
    # 4. 回音/打斷: 中文以兩字詞組比對
    (
        '''def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if len(w) > 2]''',
        '''def _words(text: str) -> list[str]:
    t = text.lower()
    out = [w for w in re.findall(r"[a-z0-9']+", t) if len(w) > 2]
    for run in re.findall(r"[\\u4e00-\\u9fff]+", t):  # 中文: 兩字一組
        out += [run[i : i + 2] for i in range(max(1, len(run) - 1))]
    return out''',
        "cjk words",
    ),
    # 5. 全中文句子也要唸
    (
        'if re.search(r"[a-z0-9]", text, re.I):',
        'if re.search(r"[a-z0-9\\u4e00-\\u9fff]", text, re.I):',
        "say cjk",
    ),
    # 6. 依中文標點分句 (中文句號後面沒有空白)
    (
        r'while m := re.match(r"^([\s\S]*?[.!?…।])(\s+)", pending):',
        r'while m := re.match(r"^([\s\S]*?(?:[.!?…।](?=\s)|[。！？；]))\s*", pending):',
        "zh sentence split",
    ),
    # 7. 辨識語言
    (
        '''            language="en",
            beam_size=5,
            vad_filter=True,
            initial_prompt=_STT_HINTS,''',
        '''            language=os.environ.get("ULTRON_STT_LANGUAGE", "zh") or None,
            beam_size=5,
            vad_filter=True,
            initial_prompt=_STT_HINTS_ZH
            if os.environ.get("ULTRON_STT_LANGUAGE", "zh").startswith("zh")
            else _STT_HINTS,''',
        "stt language",
    ),
    # 8. 中文化固定台詞
    ('self.app.mouth.say("Yes, sir?")', 'self.app.mouth.say("在，請說。")', "yes sir", 2),
    ('self.mouth.say("Ultron online.")', 'self.mouth.say("Ultron 已上線。")', "online"),
    (
        '"Sorry sir, I can\'t reach my brain right now."',
        '"抱歉，我現在連不上大腦。"',
        "brain fail",
    ),
]

BRAIN = [
    (
        "def _guard_prompt() -> str:",
        f"# {MARKER}\n_ZH_RULE = (\n"
        '    " Always reply in Traditional Chinese (繁體中文, Taiwan usage), never Simplified, "\n'
        '    "unless the user explicitly asks for another language. Keep names like Ultron, "\n'
        '    "Gmail or YouTube as they are."\n'
        ")\n\n\ndef _guard_prompt() -> str:",
        "zh rule",
    ),
    ("        + _GUARD_OUTRO\n    )", "        + _GUARD_OUTRO\n        + _ZH_RULE\n    )", "zh rule use"),
]

# Gemini 預設會先「思考」很久，超過 20 秒就被判定逾時: 降低思考量並放寬等待
BRAIN += [
    (
        """    if headers:  # a provider directly: some reject reasoning_effort
        body.pop("reasoning_effort")""",
        """    if headers:  # a provider directly: some reject reasoning_effort
        body.pop("reasoning_effort")
        if "generativelanguage.googleapis.com" in url:  # OpenUltron-zh: Gemini 少思考
            body["reasoning_effort"] = os.environ.get("ULTRON_GEMINI_EFFORT", "low")
        elif "integrate.api.nvidia.com" in url:  # OpenUltron-zh: 不思考，0.4 秒回答
            body["reasoning_effort"] = os.environ.get("ULTRON_NVIDIA_EFFORT", "none")""",
        "gemini effort",
    ),
    (
        "timeout=httpx.Timeout(60, read=20)",
        'timeout=httpx.Timeout(60, read=float(os.environ.get("ULTRON_READ_TIMEOUT", "45")))',
        "read timeout",
    ),
    (  # 失敗時把雲端回的錯誤原因寫進紀錄
        """        ) as r:
            r.raise_for_status()
            for line in r.iter_lines():""",
        """        ) as r:
            if r.status_code >= 400:  # OpenUltron-zh: log the reason
                r.read()
                logger.warning("Brain HTTP %s: %s", r.status_code, r.text[:600])
            r.raise_for_status()
            for line in r.iter_lines():""",
        "log error body",
    ),
    (
        '''    if not headers:  # OmniRoute; providers differ on reasoning_effort, so only there
        body["reasoning_effort"] = "none"''',
        '''    if not headers or "integrate.api.nvidia.com" in url:  # OpenUltron-zh: NVIDIA 也不思考
        body["reasoning_effort"] = "none"''',
        "nvidia effort chat",
    ),
    ('" Sorry, something went wrong there."', '" 抱歉，出了點問題，請再說一次。"', "error msg"),
]

HUD = [
    (
        "  lang: 'en-IN' | 'en-GB' | 'en-US' | 'hi-IN';",
        f"  lang: 'en-IN' | 'en-GB' | 'en-US' | 'hi-IN' | 'zh-TW'; // {MARKER}",
        "hud lang type",
    ),
    ("  lang: 'en-IN',", "  lang: 'zh-TW',", "hud default"),
    (
        "    s.lang === 'hi-IN'\n      ? 'Reply in simple spoken Hindi",
        "    s.lang === 'zh-TW'\n"
        "      ? 'Always reply in spoken Traditional Chinese (繁體中文, Taiwan usage), never Simplified.'\n"
        "      : s.lang === 'hi-IN'\n      ? 'Reply in simple spoken Hindi",
        "hud prompt",
    ),
    (
        '                <option value="en-IN">English (India)</option>',
        '                <option value="zh-TW">中文（台灣）</option>\n'
        '                <option value="en-IN">English (India)</option>',
        "hud option",
    ),
    (
        "        const v = hindi ? speechSynthesis.getVoices().find((x) => x.lang === 'hi-IN') : pickBrowserVoice(s.browserVoice);",
        "        const zhv = s.lang === 'zh-TW' && !s.browserVoice\n"
        "          ? speechSynthesis.getVoices().find((x) => /zh-TW/i.test(x.lang) && /Natural/i.test(x.name)) ||\n"
        "            speechSynthesis.getVoices().find((x) => /zh-TW/i.test(x.lang))\n"
        "          : undefined;\n"
        "        const v = hindi ? speechSynthesis.getVoices().find((x) => x.lang === 'hi-IN') : zhv || pickBrowserVoice(s.browserVoice);",
        "hud zh voice",
    ),
]


# 念一半自己停: 說話時麥克風聽到自己的中文語音，英文小模型聽成亂碼英文，誤判成插話。
# 中文模式下，沒錄過主人聲音就不靠聲音插話（說「停」或按 Esc / 空白鍵仍可停）。
DESKTOP += [
    (
        "    return len(words) >= 3 and sum(w in spoken for w in words) < 0.3 * len(words)\n",
        "    return len(words) >= 3 and sum(w in spoken for w in words) < 0.3 * len(words)\n"
        "\n\n"
        "def _zh_voice_guard() -> bool:\n"
        "    \"\"\"OpenUltron-zh: True when talking over Ultron may stop it.\"\"\"\n"
        "    zh = os.environ.get(\"ULTRON_STT_LANGUAGE\", \"zh\").startswith(\"zh\")\n"
        "    return not zh or voice_id.active()\n",
        "zh voice guard",
    ),
    (
        "                if _WAKE_ANY.search(heard) and voice_id.is_owner(audio):",
        "                if (\n"
        "                    _WAKE_ANY.search(heard)\n"
        "                    and voice_id.is_owner(audio)\n"
        "                    and (not mouth.speaking or _zh_voice_guard())\n"
        "                ):",
        "zh wake guard",
    ),
    (
        """                elif (
                    mouth.speaking
                    and is_barge_in(""",
        """                elif (
                    mouth.speaking
                    and _zh_voice_guard()
                    and is_barge_in(""",
        "zh barge guard",
    ),
]

# Pilot 模式: 雲端模型不思考（否則字數花光、沒產生任何操作），NVIDIA 先用較強的操作模型
PILOT = [
    (
        """    if not headers:  # OmniRoute: Pilot's own model first, the brain's if that fails
        body["reasoning_effort"] = "none"
        tries.insert(0, {**body, "model": MODEL})""",
        '''    if not headers:  # OmniRoute: Pilot's own model first, the brain's if that fails
        body["reasoning_effort"] = "none"
        tries.insert(0, {**body, "model": MODEL})
    elif "integrate.api.nvidia.com" in url:  # OpenUltron-zh: no thinking, stronger model first
        body["reasoning_effort"] = "none"
        tries.insert(0, {**body, "model": MODEL.removeprefix("nvidia/")})
    elif "generativelanguage.googleapis.com" in url:  # OpenUltron-zh
        body["reasoning_effort"] = "low"''',
        "pilot effort",
    ),
    (
        '"I couldn\'t work out what to do next, so I stopped."',
        '"我不知道下一步該怎麼做，所以先停下來了。"',
        "pilot stop msg",
    ),
]

# 一律用 Chrome 開 (HUD 視窗與 Pilot 瀏覽器)，沒有 Chrome 才用 Edge
DESKTOP += [
    (
        """EDGE = next(
    (
        p
        for p in (
""",
        """EDGE = next(  # OpenUltron-zh: Chrome first
    (
        p
        for p in (
            Path(os.environ.get("ProgramFiles", ""))
            / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", ""))
            / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Google/Chrome/Application/chrome.exe",
""",
        "hud chrome",
    ),
]

BROWSER = [
    (
        """    if any(Path(r, "Microsoft/Edge/Application/msedge.exe").exists() for r in roots):
        return {"channel": "msedge"}""",
        f"""    # {MARKER}: Chrome first
    if any(Path(r, "Google/Chrome/Application/chrome.exe").exists() for r in roots):
        return {{"channel": "chrome"}}
    if any(Path(r, "Microsoft/Edge/Application/msedge.exe").exists() for r in roots):
        return {{"channel": "msedge"}}""",
        "pilot chrome",
    ),
    (
        """                "msedge.exe",
                "brave.exe",
            ) and profile""",
        """                "msedge.exe",
                "brave.exe",
                "chrome.exe",
            ) and profile""",
        "pilot chrome window",
    ),
]

# 關掉瀏覽器自動翻譯 (翻譯會讓頁面當掉: insertBefore 錯誤)
HTML = [
    (
        '<html lang="en">',
        f'<html lang="zh-Hant" translate="no">\n<!-- {MARKER} -->',
        "no translate",
    ),
    (
        "  <title>Ultron</title>",
        '  <meta name="google" content="notranslate" />\n  <title>Ultron</title>',
        "no translate meta",
    ),
]


def _patch(path: Path, pairs: list[tuple]) -> None:
    text = path.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"已改過，跳過: {path.name}")
        return
    for old, new, label, *want in pairs:
        text = text.replace(old, new)
    bak = path.with_suffix(path.suffix + ".bak-zh")
    if not bak.exists():
        shutil.copy2(path, bak)
    path.write_text(text, encoding="utf-8")
    print(f"已修改: {path}")


def apply(repo: Path) -> None:
    targets = [
        (repo / "src/ultron/ultron_desktop.py", DESKTOP),
        (repo / "src/ultron/server/ultron_brain.py", BRAIN),
        (repo / "frontend/src/pages/UltronPage.tsx", HUD),
        (repo / "src/ultron/server/browser_control.py", BROWSER),
        (repo / "frontend/index.html", HTML),
        (repo / "src/ultron/server/pilot_mode.py", PILOT),
    ]
    for f, _ in targets:
        if not f.exists():
            raise SystemExit(f"找不到檔案: {f}")
    # 先全部檢查再寫入，避免只改一半
    for f, pairs in targets:
        text = f.read_text(encoding="utf-8")
        if MARKER in text:
            continue
        for old, _, label, *want in pairs:
            if text.count(old) != (want[0] if want else 1):
                raise SystemExit(
                    f"修改失敗 ({f.name} / {label}): OpenUltron 可能已更新，需要更新修改檔。"
                )
    for f, pairs in targets:
        _patch(f, pairs)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import zh_ui

    zh_ui.translate(repo)
    print("中文化完成。")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("用法: python zh_patch.py <OpenUltron 資料夾>")
    apply(Path(sys.argv[1]))

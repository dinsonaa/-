"""OpenUltron 介面繁體中文化（改原始碼，不用瀏覽器翻譯，所以不會當掉）。

找不到的字串會跳過，不會中斷安裝（原作者改了字也不影響使用）。
可重複執行。由 zh_patch.py 呼叫，也可單獨執行: python zh_ui.py D:\\OpenUltron
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

PAGE = "frontend/src/pages/UltronPage.tsx"
TOUR = "frontend/src/components/UltronTour.tsx"
VISION = "frontend/src/components/VisionMode.tsx"

# J = JSX 文字 (>文字<)，A = 屬性值 (="文字")，S = 單引號字串 ('文字')，R = 原樣取代
T: list[tuple[str, str, str, str]] = [
    # ---- 主畫面 ----
    (PAGE, "J", "Transcript", "對話紀錄"),
    (PAGE, "J", "Press Space or tap the core, then speak. You can also type below.",
     "按空白鍵或點核心後開始說話，也可以在下方打字。"),
    (PAGE, "J", "System", "系統"),
    (PAGE, "J", "Model", "模型"),
    (PAGE, "J", "Graphics", "顯示卡"),
    (PAGE, "J", "Speed", "速度"),
    (PAGE, "J", "Ears", "聽覺"),
    (PAGE, "J", "Voice", "語音"),
    (PAGE, "J", "Uptime", "運行時間"),
    (PAGE, "J", "Now", "目前動作"),
    (PAGE, "J", "Nothing yet. Ask me to do something.", "還沒有動作，請吩咐我做點事。"),
    (PAGE, "J", "Self test", "自我檢測"),
    (PAGE, "J", "No findings yet", "尚無發現"),
    (PAGE, "J", "Message Ultron", "傳訊息給 Ultron"),
    (PAGE, "J", "Activity", "活動紀錄"),
    (PAGE, "J", "Every tool Ultron used, newest first. Secrets and codes are hidden.",
     "Ultron 用過的每個工具，最新的在最上面。密碼和驗證碼會隱藏。"),
    (PAGE, "J", "Nothing yet.", "目前沒有。"),
    (PAGE, "J", "things I did for you", "件幫你做過的事"),
    (PAGE, "J", "ads, trackers or paywalls", "廣告、追蹤或付費牆"),
    (PAGE, "R", "l.role === 'user' ? 'You' : l.role === 'ultron' ? 'Ultron' : 'System'",
     "l.role === 'user' ? '你' : l.role === 'ultron' ? 'Ultron' : '系統'"),
    (PAGE, "S", "Standby", "待命中"),
    (PAGE, "S", "Listening for “Ultron”", "等待喚醒詞「Ultron」"),
    (PAGE, "R", "`Listening · follow-up ${", "`聆聽中 · 免喚醒 ${"),
    (PAGE, "S", "Listening", "聆聽中"),
    (PAGE, "S", "Processing", "思考中"),
    (PAGE, "S", "Speaking", "說話中"),
    (PAGE, "S", "Fresh start.", "重新開始。"),
    (PAGE, "S", "Not linked to your PC, and no cloud key yet: add one in Settings > Phone.",
     "尚未連到你的電腦，也還沒有雲端金鑰：請到 設定 > 手機 加入。"),
    # 主題色
    (PAGE, "R", "label: 'Ultron red'", "label: 'Ultron 紅'"),
    (PAGE, "R", "label: 'Neon blue'", "label: '霓虹藍'"),
    (PAGE, "R", "label: 'Arc cyan'", "label: '電弧青'"),
    (PAGE, "R", "label: 'Crimson'", "label: '緋紅'"),
    (PAGE, "R", "label: 'Gold'", "label: '金色'"),
    (PAGE, "R", "label: 'Emerald'", "label: '翡翠綠'"),
    (PAGE, "R", "label: 'Violet'", "label: '紫羅蘭'"),
    # 屬性
    (PAGE, "A", "Current time", "目前時間"),
    (PAGE, "A", "Vision mode: show Ultron anything through your webcam", "視覺模式：用攝影機給 Ultron 看東西"),
    (PAGE, "A", "Activity log", "活動紀錄"),
    (PAGE, "A", "Everything Ultron did", "Ultron 做過的所有事"),
    (PAGE, "A", "Exit voice mode (Esc)", "離開語音模式 (Esc)"),
    (PAGE, "A", "Pilot mode: tell Ultron what to do and it drives your mouse and keyboard. Esc twice stops it.",
     "Pilot 模式：告訴 Ultron 要做什麼，它會操作滑鼠和鍵盤。連按兩次 Esc 停止。"),
    (PAGE, "A", "System status", "系統狀態"),
    (PAGE, "A", "What Ultron is doing", "Ultron 正在做什麼"),
    (PAGE, "A", "Bug bounty", "漏洞賞金"),
    (PAGE, "A", "Type a command…", "輸入指令…"),
    (PAGE, "A", "Send", "送出"),
    (PAGE, "A", "Close activity log", "關閉活動紀錄"),
    (PAGE, "A", "Support Ultron", "支持 Ultron"),
    (PAGE, "A", "Close", "關閉"),
    (PAGE, "A", "Ultron settings", "Ultron 設定"),
    (PAGE, "A", "Close settings", "關閉設定"),
    (PAGE, "A", "sir", "先生"),
    (PAGE, "A", "Your name", "你的名字"),
    # 贊助視窗
    (PAGE, "J", "Free", "免費"),
    (PAGE, "J", "⭐ Star on GitHub", "⭐ 在 GitHub 按星星"),
    (PAGE, "J", "Costs nothing. Helps others find me.", "不用花錢，能幫別人找到我。"),
    (PAGE, "J", "Give a star", "給顆星星"),
    (PAGE, "J", "From India · UPI", "印度 · UPI"),
    (PAGE, "J", "A chai or coffee ☕", "請喝杯茶或咖啡 ☕"),
    (PAGE, "J", "Scan with any UPI app", "用任何 UPI App 掃描"),
    (PAGE, "J", "Outside India · crypto", "印度以外 · 加密貨幣"),
    (PAGE, "J", "Copy address", "複製地址"),
    (PAGE, "J", "Hall of fame ♥", "名人堂 ♥"),
    (PAGE, "J", "Maybe later", "以後再說"),
    # 設定
    (PAGE, "J", "Settings", "設定"),
    (PAGE, "J", "Theme", "主題色"),
    (PAGE, "J", "Look", "外觀"),
    (PAGE, "J", "Orb", "光球"),
    (PAGE, "J", "Humanoid (Sentinel hologram, full screen)", "人形（哨兵全像投影，全螢幕）"),
    (PAGE, "J", "Core", "核心"),
    (PAGE, "J", "Neural orb (red dust cloud, reacts to every state)", "神經光球（紅色粒子雲，隨狀態變化）"),
    (PAGE, "J", "Classic web (lighter, no WebGL)", "經典網狀（較省資源，不用 WebGL）"),
    (PAGE, "J", "Brain", "大腦"),
    (PAGE, "J", "Cloud first (fast, free, auto-fallback)", "雲端優先（快速、免費、自動備援）"),
    (PAGE, "J", "Local only (private, slower)", "只用本機（隱私、較慢）"),
    (PAGE, "J", "Speech recognition", "語音辨識"),
    (PAGE, "J", "Instant (browser, live captions; audio goes to Microsoft/Google)",
     "即時（瀏覽器即時字幕；聲音會傳到 Microsoft/Google）"),
    (PAGE, "J", "Private (local Whisper, ~2–4 s slower)", "隱私（本機 Whisper，慢約 2–4 秒）"),
    (PAGE, "J", "Language you speak", "你說的語言"),
    (PAGE, "J", "English (India)", "英文（印度）"),
    (PAGE, "J", "English (UK)", "英文（英國）"),
    (PAGE, "J", "English (US)", "英文（美國）"),
    (PAGE, "J", "Hindi (Ultron replies in Hindi)", "印地語（Ultron 用印地語回答）"),
    (PAGE, "J", "Voice engine", "語音引擎"),
    (PAGE, "J", "Ultron (deep, metallic)", "Ultron（低沉金屬聲）"),
    (PAGE, "J", "Instant (browser neural voices)", "即時（瀏覽器神經語音）"),
    (PAGE, "J", "Kokoro (local, ~3 s per sentence)", "Kokoro（本機，每句約 3 秒）"),
    (PAGE, "J", "Auto (best British voice)", "自動"),
    (PAGE, "J", "Speaking speed", "說話速度"),
    (PAGE, "J", "Replies", "回答長度"),
    (PAGE, "J", "Short and snappy", "簡短"),
    (PAGE, "J", "Detailed", "詳細"),
    (PAGE, "J", "Ultron calls you", "Ultron 怎麼稱呼你"),
    (PAGE, "J", "Created by (stays on this PC)", "創造者（只存在這台電腦）"),
    (PAGE, "J", "Pause before Ultron answers", "說完後等待多久才回答"),
    (PAGE, "J", "Interrupt Ultron by talking over it (best with headphones)", "說話時可打斷 Ultron（建議戴耳機）"),
    (PAGE, "J", "Mic sensitivity", "麥克風靈敏度"),
    (PAGE, "J", "Say “Ultron” to start (follow-ups within 30 s don’t need it)",
     "先說「Ultron」才開始（30 秒內接著說不用再喊）"),
    (PAGE, "J", "Your voice", "你的聲音"),
    (PAGE, "J", "Record my voice", "錄製我的聲音"),
    (PAGE, "J", "Reset my voice and start fresh", "重設我的聲音"),
    (PAGE, "J", "Owner lock", "主人鎖定"),
    (PAGE, "J", "Lock this Ultron to me", "這個 Ultron 只聽我的"),
    (PAGE, "J", "Phone", "手機"),
    (PAGE, "J", "PC address (Tailscale)", "電腦位址（Tailscale）"),
    (PAGE, "J", "Pairing key (from the PC)", "配對金鑰（從電腦取得）"),
    (PAGE, "J", "Standalone: cloud API address", "獨立模式：雲端 API 位址"),
    (PAGE, "J", "Standalone: cloud API key", "獨立模式：雲端 API 金鑰"),
    (PAGE, "J", "Standalone: model", "獨立模式：模型"),
    (PAGE, "J", "Keys stay on this phone. The cloud key is used only when the PC is out of reach.",
     "金鑰只存在這支手機。連不到電腦時才會用雲端金鑰。"),
    (PAGE, "J", "Pair my phone", "配對我的手機"),
    (PAGE, "J", "Pairing key:", "配對金鑰："),
    (PAGE, "J", "Once, in a terminal on this PC:", "在這台電腦的終端機執行一次："),
    (PAGE, "J", "Unpair all phones", "取消所有手機配對"),
    (PAGE, "J", "Supporter", "贊助者"),
    (PAGE, "J", "Supporter key", "贊助者金鑰"),
    (PAGE, "J", "Add key", "加入金鑰"),
    (PAGE, "J", "Replay the setup tour", "重看設定導覽"),
    (PAGE, "J", "Reset to defaults", "恢復預設值"),
    (PAGE, "J", "Support Ultron ♥", "支持 Ultron ♥"),
    # ---- 首次導覽 ----
    (TOUR, "J", "I'm Ultron", "我是 Ultron"),
    (TOUR, "J", "Your assistant on this PC. I answer questions, run your PC, read your mail, set reminders and check on your system, all by voice.",
     "你電腦上的助理。我能回答問題、操作電腦、讀郵件、設提醒、檢查系統，全部用語音。"),
    (TOUR, "J", "This quick setup shows you around and learns your voice, so I only take orders from you. It takes about a minute.",
     "這個快速設定會帶你認識介面並學習你的聲音，讓我只聽你的指令。大約一分鐘。"),
    (TOUR, "J", "Talking to me", "跟我說話"),
    (TOUR, "J", "Start with", "先說"),
    (TOUR, "J", "“Ultron”", "「Ultron」"),
    (TOUR, "J", ", then ask. For a minute after I answer, just keep talking.", "，再提問。我回答後一分鐘內，直接接著說就好。"),
    (TOUR, "J", "Press", "按"),
    (TOUR, "J", "Space", "空白鍵"),
    (TOUR, "J", "or click the orb to turn listening on and off.", "或點光球來開關聆聽。"),
    (TOUR, "J", "Talk over me, or say", "直接插話，或說"),
    (TOUR, "J", "“stop”", "「停」"),
    (TOUR, "J", ", to cut me off.", "，就能打斷我。"),
    (TOUR, "J", "Prefer typing? Use the box at the bottom.", "想打字？用最下面的輸入框。"),
    (TOUR, "J", "Anything that sends, deletes, pays or posts waits for your", "任何寄出、刪除、付款或發文的動作，都會等你說"),
    (TOUR, "J", "“yes”", "「好」"),
    (TOUR, "J", "What I can do", "我能做什麼"),
    (TOUR, "J", "Your screen", "你的畫面"),
    (TOUR, "J", "Left:", "左邊："),
    (TOUR, "J", "the transcript of what we said.", "我們的對話紀錄。"),
    (TOUR, "J", "Right:", "右邊："),
    (TOUR, "J", "System (CPU, memory, graphics, brain speed), Now (what I'm doing) and Self test.",
     "系統（CPU、記憶體、顯示卡、大腦速度）、目前動作，以及自我檢測。"),
    (TOUR, "J", "Click a card's title to fold it away.", "點卡片標題可以收合。"),
    (TOUR, "J", "Top right:", "右上角："),
    (TOUR, "J", "everything I did, and Settings. Settings can reset your voice and replay this tour.",
     "我做過的所有事，以及設定。設定裡可以重設聲音和重看導覽。"),
    (TOUR, "J", "You're set", "設定完成"),
    (TOUR, "J", "Try saying:", "試著說："),
    (TOUR, "J", "“Ultron, what's the weather?”", "「Ultron，今天天氣如何？」"),
    (TOUR, "J", "“Ultron, system check please.”", "「Ultron，幫我檢查系統。」"),
    (TOUR, "J", "“Ultron, remind me in ten minutes to stretch.”", "「Ultron，十分鐘後提醒我伸展。」"),
    (TOUR, "J", "to start listening.", "開始聆聽。"),
    (TOUR, "J", "Back", "上一步"),
    (TOUR, "J", "Save as my voice", "存成我的聲音"),
    (TOUR, "J", "Reset my voice", "重設我的聲音"),
    # ---- 視覺模式 ----
    (VISION, "J", "⧉ Mini", "⧉ 小視窗"),
    (VISION, "J", "⤢ Full screen", "⤢ 全螢幕"),
    (VISION, "J", "✕ Exit vision", "✕ 離開視覺模式"),
    (VISION, "J", "✋ hold while I talk: stop", "✋ 我說話時舉手：停止"),
    (VISION, "J", "☝ hold: “what is this?”", "☝ 舉食指：「這是什麼？」"),
    (VISION, "J", "⤢ Back", "⤢ 返回"),
    (VISION, "A", "Float the camera over other apps while Ultron works", "Ultron 工作時讓攝影機浮在其他視窗上"),
    (VISION, "A", "Hand gestures and object labels", "手勢與物體標籤"),
]


def translate(repo: Path) -> None:
    files: dict[str, str] = {}
    done = miss = 0
    for rel, kind, en, zh in T:
        path = repo / rel
        if rel not in files:
            if not path.exists():
                print(f"找不到 {rel}，跳過")
                files[rel] = ""
                continue
            files[rel] = path.read_text(encoding="utf-8")
        text = files[rel]
        if not text:
            continue
        e = re.escape(en)
        pat = {
            "J": (rf"(>\s*){e}(\s*<)", rf"\g<1>{zh}\g<2>"),
            "A": (rf'(=")({e})(")', rf"\g<1>{zh}\g<3>"),
            "S": (rf"'{e}'", f"'{zh}'"),
            "R": (e, zh),
        }[kind]
        new, n = re.subn(pat[0], pat[1].replace("\\", "\\\\") if kind in "SR" else pat[1], text)
        if n:
            done += 1
            files[rel] = new
        else:
            miss += 1
    for rel, text in files.items():
        if text:
            (repo / rel).write_text(text, encoding="utf-8")
    print(f"介面中文化：{done} 項完成" + (f"，{miss} 項已翻過或找不到（不影響使用）" if miss else ""))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("用法: python zh_ui.py <OpenUltron 資料夾>")
    translate(Path(sys.argv[1]))

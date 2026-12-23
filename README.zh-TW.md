# Shaula Skill Router 中文說明

[English](README.md) | 繁體中文

你對 AI 助手說要做什麼，它從你電腦上**已經安裝**的 skill 裡，找出最適合的那幾個。
支援 Claude Code 和 Codex，可以用中文或英文找。搜尋在你的電腦上進行，不會把 skill 內容或你的需求傳出去。

## 什麼時候用得到

| 你遇到的情況 | 它幫你做的事 |
|---|---|
| 自己寫 Python 程式，搭配在自己電腦上跑的模型 | 程式呼叫 `find_skills`，只把最相關的幾個 skill 交給模型 |
| 裝了幾十、幾百個 skill，AI 常常沒用到對的那個 | 依任務找出最多 5 個候選，讓 AI 看過說明再選 |
| 記得裝過某個 skill，但忘了名稱 | 說出用途就能找，不用記名稱 |
| skill 的說明是英文，你習慣用中文問 | 中文、英文需求會一起比對 |
| Claude Code 和 Codex 都有在用，搞不清楚哪邊裝了什麼 | 兩邊一起找，並標出每個 skill 裝在哪一邊 |
| 自己寫的 skill，AI 老是找不到 | 替它加上你平常會說的話，之後照那樣說就找得到 |
| 想裝別人的 skill，擔心有問題 | 先用 `shaula-scan` 掃描可疑內容 |

skill 裝得越多，AI 能看到的說明就越少：例如 Codex 的 skill 清單有長度上限，超過時會自動縮短每個 skill 的說明。
這時候用搜尋的方式找，AI 可以再讀候選 skill 的完整說明。

## 什麼時候不需要

- **只裝了幾個 skill**：AI 自己就看得完，不必多裝這個。
- **已經知道要用哪個 skill**：直接叫它的名稱比較快。
- **想找還沒安裝的 skill**：這一版預設只找你電腦上已經有的。
- **只用瀏覽器版的 ChatGPT 或 claude.ai**：它們連不到你電腦上的程式。

## 安裝

需要 Python 3.10 以上。

**第 1 步：安裝套件**

```bash
pip install "shaula-skill-router[mcp]"
```

**第 2 步：安裝外掛**

Claude Code，在對話框輸入：

```
/plugin marketplace add shaula-ai/Shaula-Skill-Router
/plugin install shaula-skill-router@shaula
```

Codex，在終端機輸入：

```bash
codex plugin marketplace add shaula-ai/Shaula-Skill-Router
codex plugin add shaula-skill-router@shaula
```

**第 3 步：重新啟動 Claude Code 或 Codex**

以後要更新，先執行 `pip install --upgrade shaula-skill-router`，再更新外掛：Claude Code 執行
`claude plugin marketplace update shaula` 和 `claude plugin update shaula-skill-router@shaula`；Codex 執行
`codex plugin marketplace upgrade shaula`，再執行一次上面的 `codex plugin add`。最後重新啟動。

想確認它讀得到你的 skill，可以執行下面這行，它會列出找到的每一個：

```bash
shaula-installed
```

Claude Desktop、Cursor 和其他 MCP 用戶端的設定方式，見[外掛說明](plugins/shaula-skill-router/README.md)。

## 使用方式

裝好之後，直接請 AI 找 skill 就可以，不用記指令。例如：

- 「幫我找一個可以檢查合約的 skill」
- 「我要做簡報，有沒有適合的 skill？」
- 「我之前裝過一個處理逾期帳款的 skill，用 shaula 查它叫什麼名字」

### 讓 AI 每次做事前先找 skill

如果你只交辦任務、沒提到 skill（例如「幫我看這份合約」），AI 常常會直接動手，不會先搜尋。想讓它每次都先找，
把下面這段加到 `AGENTS.md`（Codex）或 `CLAUDE.md`（Claude Code）。放在專案裡只對該專案有效，放在
`~/.codex` 或 `~/.claude` 則全部有效：

```
Before you start a task, other than a quick question or a small edit, use the shaula-skill-router
skill to look for an installed skill that covers it.
```

意思是：除了簡單問答和小修改，開始做事之前，先找有沒有已安裝的 skill 可以用。

### 搜尋結果長什麼樣子

AI 會同時用中文和英文搜尋，拿到像這樣的候選清單，再挑一個來用：

```json
{
  "id": 115,
  "name": "contract-review",
  "brief": "Lightweight NDA, MSA, and vendor contract review for SMBs ...",
  "installed": ["claude"],
  "match": "nearest"
}
```

AI 助手可能會問你要不要允許使用 `shaula` 的工具，選擇允許才會搜尋。

**說清楚要做什麼，會比描述問題更容易找到。**「檢查租約，標出對房客不利的條款」比「房東給的合約我看不懂」好找。

### 替自己的 skill 加上常用說法

```bash
shaula-add 你的skill資料夾 --trigger "整理週報" --trigger "把這週做的事寫成報告"
shaula-add --list
shaula-add --remove 名稱
```

這些說法只存在你的電腦上，重新啟動 AI 助手後生效。加入時會先掃描，發現嚴重問題就不會加入。skill 的檔案之後有改動，
`unreviewed` 標籤就會失效（`caution` 標籤會留著）；用資料夾路徑重新加入一次，就會重新掃描整個資料夾；只給 SKILL.md 的路徑時，只會掃描那一個檔案。已經加過的 skill 要補說法，寫名稱即可，但不會重新掃描：
`shaula-add 名稱 --trigger "..."`。

### 安裝別人的 skill 之前先掃描

```bash
shaula-scan skill資料夾
shaula-scan 作者/倉庫 --skill 名稱
```

請給整個資料夾；只給 SKILL.md 的話，只會讀那一個檔案。第二行會從 GitHub 取得該 skill 來掃描，不會執行它，
需要 git 2.29 以上。沒有讀到的檔案會列在 `not read`。掃描沒發現問題不代表一定安全，
安裝前還是要自己看過內容。

別人給的專案裡也可能附有 skill。它們會一起被搜尋到，結果裡標示 `project: true`，不會取代你自己同名的 skill；
專案不是你自己的時候，使用前請先看過內容。

## 用 Python 搭配自己電腦上的模型

只安裝套件，模型不會自己變厲害，要由你的程式去呼叫它。`find_skills` 會回傳符合需求的已安裝 skill，包含名稱、
完整說明和 `SKILL.md` 的位置，不需要另外的搜尋模型，也不用啟動伺服器。沒裝搜尋模型時，沒有相同字詞就回傳空的
清單；裝了搜尋模型時，一定會回傳最接近的幾個，即使都不適合。下面是搭配 [Ollama](https://ollama.com) 的例子：

```python
import json
from pathlib import Path

import ollama                              # pip install ollama
from shaula.router import find_skills      # pip install shaula-skill-router

MODEL = "qwen3:8b"
request = "幫我看這份合約有沒有對我不利的條款"

def ask(system, form=None):
    return ollama.chat(MODEL, format=form, think=False, options={"temperature": 0}, messages=[
        {"role": "system", "content": system}, {"role": "user", "content": request}]).message.content

# 1. 請模型把需求寫成一句話，中文一句、英文一句。
form = {"type": "object", "required": ["chinese", "english"],
        "properties": {"chinese": {"type": "string"}, "english": {"type": "string"}}}
task = json.loads(ask(
    "The user wants something done. Do not do it. Write what is to be done as one short, direct sentence "
    "(what is done, to what, with what result), once in Traditional Chinese and once in English. When the "
    "user describes a problem, write the task that would solve it. Keep product names and file types as "
    "written.", form))

# 2. Python 用這兩句加上使用者原本的話，搜尋已安裝的 skill。
found = find_skills(task["chinese"], task["english"], request, k=10)
if not found:
    raise SystemExit("已安裝的 skill 裡沒有符合這個需求的。")

# 3. 模型從找到的幾個裡面挑一個。
listed = "\n".join(f"- {skill['name']}: {skill['description']}" for skill in found)
name = ask(f"These skills on the user's computer may fit the user's request:\n{listed}\n\nChoose the one that "
           "fits best. Reply with only the skill's name, exactly as written, and nothing else.").strip()
# 名稱相同時，優先用自己的，不用專案附帶的
skill = next((skill for skill in sorted(found, key=lambda skill: skill.get("project", False)) if skill["name"] == name), found[0])
print(skill["name"], skill["source"]["path"])
instructions = Path(skill["source"]["path"]).read_text(encoding="utf8")   # 照做之前先看過內容
```

實測用 `qwen3:8b`，模擬電腦裝了 200 個 skill，60 題中文需求都沒有用來調整過排序，每種 20 題：

| 需求 | 模型挑對的比例 |
|---|---|
| 說清楚任務 | 90% |
| 說得模糊 | 75% |
| 只描述問題 | 65% |

最長的提示是 1,324 個 token。如果把 200 個 skill 的名稱和說明全部放進提示，大約要 16,000 個 token，而 Ollama 在
我們測試的電腦上預設只能放 4,096 個。

## 三種安裝版本

| 安裝指令 | 大小 | 找法 |
|---|---|---|
| `pip install "shaula-skill-router[mcp]"` | 約 80 MB | 比對字詞 |
| `pip install "shaula-skill-router[mcp,onnx]"` | 約 337 MB，另加 265 MB 的模型資料夾 | 比對意思，用壓縮過的模型 |
| `pip install "shaula-skill-router[mcp,local]"` | 約 2 GB | 比對意思，用完整模型 |

先用第一種就好。第二種要先自己產生模型資料夾，步驟見[英文說明](README.md#the-compressed-search-model)。

## 找得準不準

下表是「第 1 名就是正確的」比例。測試模擬電腦裝了 200 個 skill，每列搜尋 1,600 次，題目對應的 skill 都沒有用來調整過排序：

| 需求 | 比對字詞 | 比對意思（0.3.1） | 比對意思（0.3.2） |
|---|---|---|---|
| 說清楚任務，中文加英文 | 93.9% | 80.5% | 95.8% |
| 說清楚任務，只有中文 | 76.5% | 50.3% | 83.6% |
| 說得模糊，由 AI 改寫後搜尋 | 71.9% | 57.9% | 77.3% |
| 只描述問題，由 AI 改寫後搜尋 | 64.6% | 28.6% | 67.8% |

「比對字詞」是第一種安裝版本，「比對意思」用的是壓縮過的模型。0.3.1 比對意思時少算了相同的字詞，所以反而比較差，0.3.2 已修正。

題目是由模型看著 skill 的說明寫的，實際使用時可能會低一些。

## 常見問題

**`shaula` 顯示連線失敗**
通常是系統找不到 `shaula-mcp` 這個指令。在終端機執行 `shaula-mcp --help`：如果說找不到指令，就把 Python 的
`Scripts`（Windows）或 `bin`（macOS、Linux）資料夾加進 `PATH`，再重新啟動 AI 助手。Claude Code 連線失敗後，
要等 15 分鐘才會再試一次。

**有些 skill 找不到**
它會讀 `~/.claude/skills`、`~/.codex/skills`、`~/.agents/skills`、兩邊已安裝的外掛，以及目前專案裡的 skill
資料夾。放在別處的，把資料夾的完整路徑設到環境變數 `SHAULA_SKILL_DIRS`（相對路徑會當成專案裡的資料夾）。沒有寫說明（description）的 skill 不會列出來。

**會不會上傳我的資料？**
不會。它只讀每個 skill 的名稱和說明，搜尋在你的電腦上進行，這一版也不會回傳使用資料。只有這些情況會連到外面：

- 用 `shaula-scan` 或 `shaula-add` 指定網路上的 skill。
- 你自己用 `--external` 啟動伺服器，這時會把關鍵字或 skill 名稱傳給 skills.sh。
- 使用完整模型的版本，第一次會從 Hugging Face 下載模型（約 1.1 GB）。

**會不會自動安裝或執行 skill？**
不會。它只負責找，要不要用由你和 AI 助手決定。

## 授權

程式採用 [AGPL-3.0](LICENSE)，外掛資料夾採用 [Apache-2.0](plugins/shaula-skill-router/LICENSE)。
在自己的電腦或公司內使用，沒有額外義務。如果你修改後散布，或把修改版架成網路服務給別人用，就要以相同授權提供原始碼。
搜尋到的 skill 屬於各自的作者，授權也各自不同。

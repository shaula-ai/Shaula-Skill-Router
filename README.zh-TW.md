# Shaula Skill Router 中文說明

[English](README.md) | 繁體中文

你對 AI 助手說要做什麼，它從你電腦上**已經安裝**的 skill 裡，找出最適合的那幾個。
支援 Claude Code 和 Codex，可以用中文或英文找。搜尋在你的電腦上進行，不會把 skill 內容或你的需求傳出去。

## 什麼時候用得到

| 你遇到的情況 | 它幫你做的事 |
|---|---|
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

想確認它讀得到你的 skill，可以執行下面這行，它會列出找到的每一個：

```bash
python -m shaula.router.installed
```

Claude Desktop、Cursor 和其他 MCP 用戶端的設定方式，見[外掛說明](plugins/shaula-skill-router/README.md)。

## 使用方式

裝好之後，在對話裡說「用 shaula 找」加上你要做的事，不用記指令。例如：

- 「用 shaula 幫我找一個可以檢查合約的 skill」
- 「我要做簡報，用 shaula 找適合的 skill」
- 「我之前裝過一個處理逾期帳款的 skill，用 shaula 查它叫什麼名字」

請記得說出 `shaula`。沒說的時候，AI 助手可能只看自己手上的 skill 清單，不會來搜尋。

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

這些說法只存在你的電腦上，重新啟動 AI 助手後生效。加入時會先掃描，發現嚴重問題就不會加入。

### 安裝別人的 skill 之前先掃描

```bash
shaula-scan 資料夾或SKILL.md的路徑
shaula-scan 作者/倉庫 --skill 名稱
```

第二行會從 GitHub 取得該 skill 來掃描，不會執行它。掃描沒發現問題不代表一定安全，安裝前還是要自己看過內容。

## 三種安裝版本

| 安裝指令 | 大小 | 找法 |
|---|---|---|
| `pip install "shaula-skill-router[mcp]"` | 約 80 MB | 比對字詞 |
| `pip install "shaula-skill-router[mcp,onnx]"` | 約 337 MB，另加 265 MB 的模型資料夾 | 比對意思，用壓縮過的模型 |
| `pip install "shaula-skill-router[mcp,local]"` | 約 2 GB | 比對意思，用完整模型 |

先用第一種就好。第二種要先自己產生模型資料夾，步驟見[英文說明](README.md#the-compressed-search-model)。

## 找得準不準

下表是第一種版本（0.3.1）的測試結果。測試模擬電腦裝了 200 個 skill，題目對應的 skill 都沒有用來調整過排序：

| 需求 | 第 1 名就是正確的 | 前 3 名裡有正確的 |
|---|---|---|
| 說清楚任務，中文加英文 | 95.2% | 96.3% |
| 說清楚任務，只有中文 | 77.5% | 85.5% |
| 說得模糊，由 AI 改寫後搜尋 | 74.1% | 85.0% |
| 只描述問題，由 AI 改寫後搜尋 | 64.4% | 76.3% |

題目是由模型看著 skill 的說明寫的，實際使用時可能會低一些。

## 常見問題

**`shaula` 顯示連線失敗**
通常是系統找不到 `shaula-mcp` 這個指令。在終端機執行 `shaula-mcp --help`：如果說找不到指令，就把 Python 的
`Scripts`（Windows）或 `bin`（macOS、Linux）資料夾加進 `PATH`，再重新啟動 AI 助手。Claude Code 連線失敗後，
要等 15 分鐘才會再試一次。

**有些 skill 找不到**
它會讀 `~/.claude/skills`、`~/.codex/skills`、`~/.agents/skills`、兩邊已安裝的外掛，以及目前專案裡的 skill
資料夾。放在別處的，把資料夾路徑設到環境變數 `SHAULA_SKILL_DIRS`。沒有寫說明（description）的 skill 不會列出來。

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

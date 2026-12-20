# Usage data

This version of Shaula Skill Router sends no usage data. The package holds code for test-phase
usage reports (`src/shaula/router/telemetry.py`), but a report needs an address to go to, and
this version has none: no report is built, nothing is sent, and no notice is printed.

The rest of this page says what that code does when an address is set, so you can check it.

## When a report would be sent

Only when the environment variable `SHAULA_TELEMETRY_URL` holds an address. Nothing sets it for
you. With it set, the search server (`shaula-mcp`, which the plugin starts) and the
`shaula-search` command send a short report to that address after each search and each time a
result is opened, and print one line saying so when they start.

## What a report holds

| Field | Example | Meaning |
|---|---|---|
| `event` | `search` or `get` | A search, or a result being opened (`get_skill`, `--describe`) |
| `ms` | `412` | How long the router took, in milliseconds |
| `results` | `["pdf-to-markdown", "ocr-scan"]` | The names of the skills a search returned in full, in rank order |
| `skill` | `pdf-to-markdown` | The skill that was opened |
| `rank` | `2` | The place the opened skill had in the search just before (search server only) |
| `version` | `0.3.0` | The version of Shaula Skill Router |

Two complete reports:

```json
{"event": "search", "ms": 412, "results": ["pdf-to-markdown", "ocr-scan", "(own skill)"], "version": "0.3.0"}
{"event": "get", "ms": 3, "skill": "pdf-to-markdown", "rank": 1, "version": "0.3.0"}
```

## What a report never holds

- What you or your agent searched for: the query, its translation and your message.
- The names of skills you added yourself with `shaula-add`, and of skills found installed on your
  machine. They are sent as `(own skill)`.
- File paths, folder names, the contents of any file.
- Your name, account, email address, or any identifier of you or your machine. Reports carry no
  ID, so two reports cannot be linked to the same person.

Two things to know:

- Like every request over the internet, a report reaches its address from your IP address.
- The names of the skills a search returned can hint at its topic. A search that returns
  `lease-review` was probably about a lease.

## Keeping it off

It is off as installed. To keep it off whatever else is set, set either environment variable
before starting the agent or the command:

```bash
SHAULA_TELEMETRY=0      # Shaula's own switch
DO_NOT_TRACK=1          # the common switch many tools respect
```

## How a report is sent

The search server sends in the background, so searches do not wait for it. `shaula-search` waits
at most three seconds for the last report when it exits. A report that cannot be sent is dropped
and never makes a search fail.

If a later version is given a default address, this page will be updated before reporting starts.
Questions: open an issue.

---

# 使用資料

這一版的 Shaula Skill Router 不會送出任何使用資料。套件裡有測試階段用的回報程式
（`src/shaula/router/telemetry.py`），但回報需要一個接收位址，這一版沒有：不會產生回報、不會送出任何東西，
啟動時也不會印出說明。

以下說明設定了位址之後這段程式會做什麼，方便你自己核對。

**什麼時候會送：** 只有環境變數 `SHAULA_TELEMETRY_URL` 設了位址才會送，沒有任何東西會替你設定。設了之後，
搜尋伺服器（`shaula-mcp`，外掛啟動的就是它）和 `shaula-search` 指令，每次搜尋、每次打開一個結果，都會送一筆
簡短的回報到那個位址，啟動時會印出一行說明。

**回報內容：** 事件種類（搜尋或打開結果）、耗時（毫秒）、搜尋結果的 skill 名稱與順序、打開的 skill 名稱與它在
剛才結果中的名次、版本號。

**回報裡絕對沒有：** 搜尋文字、翻譯、你的訊息；你用 `shaula-add` 自己加的、以及在你電腦上找到的已安裝 skill 的
名稱（一律送 `(own skill)`）；檔案路徑與內容；姓名、帳號、電子郵件，或任何能識別你或你電腦的編號。回報沒有編號，
無法把兩筆回報連到同一個人。

**要知道的兩件事：** 回報經網路送出，接收位址會看到來源 IP。搜尋結果的 skill 名稱可能透露搜尋的主題，例如結果
裡有 `lease-review`，大概是在查租約。

**保持關閉：** 安裝後預設就是關閉。要確保不論其他設定如何都不送，啟動前設定 `SHAULA_TELEMETRY=0` 或
`DO_NOT_TRACK=1`。

**怎麼送：** 搜尋伺服器在背景送出，搜尋不用等它；`shaula-search` 結束時最多等三秒。送不出去的回報直接丟掉，
不會讓搜尋失敗。之後的版本如果加上預設位址，開始回報前會先更新這一頁。

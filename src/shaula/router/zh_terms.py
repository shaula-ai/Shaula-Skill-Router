"""English words for common Chinese task words, for the keyword search alone.

Most installed skills are described only in English, and a Chinese request shares no word with
them. Agents are asked to send an English wording too; this small list is for the requests that
come without one. It is a word list, not a translator: a word it does not know is left out.
"""

_LIST = """
合約 契約 合同=contract agreement|租約=lease contract|保密協議=nda confidentiality|條款=terms clause|法律 法務=legal law|法規 合規=compliance regulation|隱私=privacy|授權 許可證=license|專利=patent|商標=trademark
簡報 投影片 幻燈片=presentation slides pptx deck|文件 文檔=document docs|說明文件=documentation|試算表 電子表格=spreadsheet excel xlsx|表格=table spreadsheet|表單=form|填寫=fill|圖表=chart graph|報表=report|報告=report|履歷 簡歷=resume cv|求職信=cover letter|面試=interview|會議記錄 會議紀錄=meeting notes minutes|會議=meeting|筆記=notes|摘要 總結=summary summarize|大綱=outline|範本 模板=template|信件 郵件 電子郵件=email|收件匣=inbox|行事曆 日曆=calendar|排程=schedule|待辦=todo task|提醒=reminder|清單=list checklist|手冊=handbook manual|書=book
翻譯=translate translation|在地化 本地化=localization|潤稿 潤飾=edit polish|校對=proofread|改寫=rewrite|寫作=writing|文章=article|部落格=blog|文案=copywriting copy|小說=novel fiction|故事=story|劇本=script screenplay|論文=paper thesis academic|文獻=literature|引用=citation|研究=research|新聞=news|電子報=newsletter|字幕=subtitles captions|逐字稿=transcript|語音=voice speech audio|轉錄=transcribe
行銷 營銷=marketing|廣告=ads advertising|品牌=brand|社群 社交=social media|貼文=post social|活動=campaign event|搜尋引擎=seo search|關鍵字 關鍵詞=keyword|競品 競爭對手=competitor competitive|市場=market|客戶 顧客=customer client|客服=customer support|銷售 業務=sales|名單 潛在客戶=leads|訂閱=subscription|定價 價格=pricing price|提案=proposal|商業=business|創業 新創=startup|策略=strategy|產品=product|需求=requirements|使用者 用戶=user|路線圖=roadmap|電商=ecommerce shop|商店=store shop|訂單=order|庫存=inventory stock|物流=logistics shipping
發票=invoice|帳款=invoice receivable|逾期=overdue|催收 追討=collect chase|帳單=bill billing|記帳 會計=accounting bookkeeping|財務 財報=finance financial|預算=budget|現金流=cash flow|稅務 報稅=tax|薪資 薪水=payroll salary|付款 支付=payment|金流=payment|股票=stock|投資=investment|交易=trading transaction|加密貨幣=crypto|保險=insurance|人資 招募 招聘=hiring recruiting hr|員工=employee|專案 項目=project|團隊=team
程式碼 代碼=code|程式=program code|函式 函數=function|重構=refactor refactoring|除錯 調試=debug debugging|錯誤 報錯=error bug|修復 修正=fix|當機 崩潰=crash|日誌=log logging|測試=test testing|單元測試=unit test|整合測試=integration test|端對端=e2e end-to-end|自動化=automation automate|審查 審核=review audit|檢查=check review|品質 質量=quality|效能 性能=performance|優化 最佳化=optimize optimization|變慢 很慢=slow performance|快取 緩存=cache caching|記憶體=memory|壓力測試=load stress test|版本控制=git version|版本=version release|提交=commit|合併=merge|分支=branch|衝突=conflict|發布 發佈=release publish|更新日誌=changelog|部署=deploy deployment|容器=docker container|伺服器 服務器=server|雲端=cloud|監控=monitoring|警報 告警=alert|備份=backup|網域 域名=domain dns|網路 網絡=network|架構=architecture|設計模式=design patterns|微服務=microservices|後端=backend|前端=frontend|全端=fullstack|接口 介面=api interface|串接 整合=integration integrate|框架=framework|套件 依賴=package dependency|升級=upgrade|遷移 搬移=migrate migration|設定 配置=configuration setup|安裝=install setup|權限=permission access|登入 登錄=login authentication|認證 驗證=authentication verify validation|密碼=password|加密=encryption|漏洞=vulnerability security|安全 資安=security|攻擊=attack|滲透=penetration pentest|爬蟲 爬取=scrape scraping crawler|瀏覽器=browser|擴充功能=extension|外掛 插件=plugin|命令列 終端機=cli terminal command|腳本=script|正規表達式=regex|非同步=async|並行 併發=concurrency parallel|型別=types typing|狀態管理=state management|元件 組件=component
資料庫 數據庫=database sql|資料表=table schema|查詢=query|索引=index|資料 數據=data|資料分析 數據分析=data analysis analytics|分析=analysis analyze|統計=statistics|視覺化 可視化=visualization|儀表板=dashboard|清理 清洗=clean cleaning|資料管線=pipeline etl|機器學習=machine learning|深度學習=deep learning|模型=model|訓練=training|微調=fine-tuning|推論=inference|評估 評測=evaluation evaluate|提示詞=prompt|代理=agent|智能體=agent|聊天機器人=chatbot bot|機器人=bot robot|人工智慧 人工智能=ai|知識庫=knowledge base|向量=vector embedding|搜尋 搜索=search|記憶=memory|工作流程 工作流=workflow|流程=process workflow|流程圖=flowchart diagram|架構圖=architecture diagram|心智圖=mindmap|圖片 圖像 影像=image|照片=photo|插圖=illustration|圖示 圖標=icon|標誌=logo|海報=poster|影片 視頻=video|剪輯=video editing|動畫=animation|音樂=music|音訊 音頻=audio|播客=podcast|直播=livestream stream|設計=design|設計系統=design system|配色 顏色=color palette|排版=layout typography|字型 字體=font typography|網站=website web|網頁=web page|登陸頁 著陸頁=landing page|響應式=responsive|無障礙=accessibility|使用者體驗=ux|使用者介面=ui|原型=prototype wireframe|手機=mobile|應用程式 應用=app application|上架=app store release|遊戲=game|三維 立體=3d|地圖=map|天氣=weather|硬體=hardware|韌體 嵌入式=firmware embedded|物聯網=iot
學習=learning study|教學 教程=tutorial teaching|課程=course curriculum|考試 測驗=exam quiz|作業=homework assignment|老師 教師=teacher|學生=student|語言=language|英文 英語=english|單字=vocabulary|數學=math|醫療 醫學=medical health|健康=health|運動 健身=fitness workout|飲食 營養=nutrition diet|食譜=recipe cooking|旅遊 旅行=travel trip|行程=itinerary|購物=shopping|房地產 房屋=real estate property|決策=decision|規劃 計畫 計劃=plan planning|腦力激盪=brainstorm|目標=goals|習慣=habits|風險=risk|下載=download|上傳=upload|轉換=convert|匯出 導出=export|匯入 導入=import|壓縮=compress|命名=naming|通知=notification|檔案=file|資料夾=folder|截圖=screenshot|掃描=scan|生成 產生=generate|同步=sync
"""
# Traditional characters used above and their simplified forms. Both the list and the request are
# folded to simplified, which is one form per character; the other way is ambiguous.
_FOLD = str.maketrans(
    "並佈併備傳價儀優冊別創劃劇動務匯協員單圖團報場壓夾學審寫專尋對導師帳幣庫廣後復態慣憶應戲戶掃掛換擊據"
    "擴數曆書會條業構樂標機檔檢權歷氣決測滲潛潤潰瀏無燈營爭狀獻現產畫當療發監盪碼礙稅競筆範簡紀約級終組結"
    "絡統維綱網線緩練縮總習聞聯職腦腳蟲衝裝規視覺覽訂計訊討訓記設許評詞詢試誌認語誤說課調論證識譜譯議變財"
    "貨貼資質賴購載輯轉辦遊運達遷郵醫銷錄錯鍵閱關陸隊險隱雲電韌響頁項預頻顏顧風飲飾養驗體",
    "并布并备传价仪优册别创划剧动务汇协员单图团报场压夹学审写专寻对导师帐币库广后复态惯忆应戏户扫挂换击据"
    "扩数历书会条业构乐标机档检权历气决测渗潜润溃浏无灯营争状献现产画当疗发监荡码碍税竞笔范简纪约级终组结"
    "络统维纲网线缓练缩总习闻联职脑脚虫冲装规视觉览订计讯讨训记设许评词询试志认语误说课调论证识谱译议变财"
    "货贴资质赖购载辑转办游运达迁邮医销录错键阅关陆队险隐云电韧响页项预频颜顾风饮饰养验体")

WORDS = {word.translate(_FOLD): english.split()
         for entry in _LIST.strip().replace("\n", "|").split("|")
         for chinese, english in [entry.split("=")] for word in chinese.split()}
_LONGEST = max(map(len, WORDS))


def english(text):
    """The English words for the Chinese task words in text, longest match first."""
    text = text.translate(_FOLD)
    found, at = [], 0
    while at < len(text):
        for size in range(min(_LONGEST, len(text) - at), 0, -1):
            if text[at:at + size] in WORDS:
                found += WORDS[text[at:at + size]]
                at += size
                break
        else:
            at += 1
    return " ".join(dict.fromkeys(found))

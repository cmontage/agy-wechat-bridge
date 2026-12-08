#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Automated Test Suite for Antigravity WeChat Bridge
Validates core configuration, session management, rule engine,
prompt assembler, meme matcher, and UI instantiation.
"""

import sys
import os
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def test_core():
    print("[1/5] Testing ConfigManager & Personas...")
    from core.config_manager import ConfigManager, GEMINI_PATH
    cm = ConfigManager()
    assert cm.get("general", "poll_interval") == 0.5
    personas = cm.get_personas()
    assert "tieba_bro" in personas and personas["tieba_bro"]["name"] == "贴吧老哥"
    prompt = cm.get_active_persona_prompt()
    assert len(prompt) > 0
    # Test GEMINI.md synchronization while preserving original GEMINI.md state (e.g. empty runtime/GEMINI.md)
    had_orig_gemini = os.path.exists(GEMINI_PATH)
    orig_gemini_text = open(GEMINI_PATH, "r", encoding="utf-8").read() if had_orig_gemini else ""
    try:
        cm.sync_gemini_md(prompt)
        assert os.path.exists(GEMINI_PATH)
        with open(GEMINI_PATH, "r", encoding="utf-8") as f:
            gemini_cnt = f.read()
        assert "[profile:" in gemini_cnt
    finally:
        if had_orig_gemini:
            with open(GEMINI_PATH, "w", encoding="utf-8") as f:
                f.write(orig_gemini_text)
        elif os.path.exists(GEMINI_PATH):
            os.remove(GEMINI_PATH)
    print("  -> ConfigManager OK. Active persona prompt length:", len(prompt))

    print("[2/5] Testing SessionManager...")
    from core.session_manager import SessionManager
    sm = SessionManager()
    s = sm.record_activity("test_wxid_123", "测试好友", "private", "conv_abc_999")
    assert s["chat_id"] == "test_wxid_123"
    assert sm.get_conversation_id("test_wxid_123") == "conv_abc_999"
    assert sm.get_session("test_wxid_123") is not None
    assert sm.get_session("test_wxid_123")["conversation_id"] == "conv_abc_999"
    old_id = sm.reset_conversation("test_wxid_123")
    assert old_id == "conv_abc_999"
    assert sm.get_conversation_id("test_wxid_123") is None
    sm.delete_session("test_wxid_123")
    print("  -> SessionManager OK.")

    print("[3/5] Testing RuleEngine & Anti-Looping...")
    from core.rule_engine import RuleEngine
    re = RuleEngine(cm, sm)
    # Master test
    cm.set("permissions", "masters", ["my_master_id"], auto_save=False)
    assert re.is_master("my_master_id", "昵称") is True
    assert re.is_master("stranger_id", "路人") is False

    # Blocklist test
    assert re.is_blocked("微信团队", "微信团队", "gh_123", "gh_123") is True
    assert re.is_blocked("朋友A", "朋友A", "wxid_aaa", "wxid_aaa") is False

    # Anti-looping test
    re.record_outgoing("你好，这是一条自动回复")
    assert re.is_loopback_echo("wxid_me", "filehelper", "你好，这是一条自动回复", "wxid_me") is True
    # Different user repeating bot message must NOT be treated as echo
    assert re.is_loopback_echo("wxid_other", "group@chatroom", "你好，这是一条自动回复", "wxid_me") is False
    # Bot's own message with status=2 must be treated as echo
    assert re.is_loopback_echo("wxid_me", "group@chatroom", "不同内容", "wxid_me", status=2) is True
    print("  -> RuleEngine OK.")

    print("[4/6] Testing PromptAssembler & MemeManager...")
    from core.prompt_assembler import PromptAssembler
    from bridge.meme_manager import MemeManager

    pa = PromptAssembler(cm)
    composed = pa.assemble(
        message="帮我查下明天的天气",
        sender_name="张三",
        sender_id="wxid_zs",
        chat_name="张三",
        is_group=False,
        is_master=False,
        at_me=True
    )
    assert "【安全围栏约束】" in composed
    assert "张三" in composed

    mm = MemeManager(cm)
    cleaned, memes = mm.process_reply_text("哈哈哈哈笑死我了[表情: 开心]")
    assert "哈哈哈哈笑死我了" in cleaned

    # Test multi-variant random sampling for memes
    fake_memes = [
        {"filename": "开心.png", "name": "开心", "path": "/path/开心.png"},
        {"filename": "开心1.jpg", "name": "开心1", "path": "/path/开心1.jpg"},
        {"filename": "开心2.gif", "name": "开心2", "path": "/path/开心2.gif"},
        {"filename": "开心_3.png", "name": "开心_3", "path": "/path/开心_3.png"},
        {"filename": "开心(4).webp", "name": "开心(4)", "path": "/path/开心(4).webp"},
        {"filename": "不开心.png", "name": "不开心", "path": "/path/不开心.png"},
        {"filename": "开心果.png", "name": "开心果", "path": "/path/开心果.png"},
    ]
    mm.memes = fake_memes
    sampled = {mm.match_meme("开心") for _ in range(50)}
    assert len(sampled) >= 3, f"Expected multi-variant random sampling, got {sampled}"
    assert "/path/不开心.png" not in sampled
    assert "/path/开心果.png" not in sampled

    # Test automatic emotion extraction and prompt hydration
    emotions = mm.get_available_emotions()
    assert isinstance(emotions, list)
    prompt_hint = mm.get_emotion_prompt_text()
    assert "【当前可用表情包情绪库】" in prompt_hint

    # Test PromptAssembler with MemeManager
    pa_with_meme = PromptAssembler(cm, meme_manager=mm)
    assembled = pa_with_meme.assemble(
        message="你好",
        sender_name="测试用户",
        sender_id="wxid_test",
        chat_name="测试用户",
        is_group=False,
        is_master=False
    )
    assert "【当前可用表情包情绪库】" in assembled

    from bridge.wechat_worker import WeChatWorker
    quote_xml = '''wxid_user123:\n<?xml version="1.0"?>
    <msg><appmsg><title>你怎么看</title><type>57</type>
    <refermsg><type>1</type><chatusr>wxid_bot</chatusr><displayname>小皇</displayname>
    <content>今天天气真好</content></refermsg></appmsg></msg>'''
    q_res = WeChatWorker.parse_quote_message(quote_xml)
    assert q_res is not None
    assert q_res["title"] == "你怎么看"
    assert q_res["ref_chatusr"] == "wxid_bot"
    assert q_res["ref_display"] == "小皇"
    assert q_res["ref_content"] == "今天天气真好"
    print("  -> PromptAssembler, MemeManager & QuoteParser OK.")

    print("[5/6] Testing CognitiveEngine (Profiles, Memories, Todos & Parsing)...")
    from core.cognitive_engine import CognitiveEngine
    import tempfile
    test_db = os.path.join(tempfile.gettempdir(), f"test_cognitive_{int(time.time()*1000)}.db")
    ce = CognitiveEngine(db_path=test_db)

    # 1. Profile test
    ce.update_profile_tag("wxid_test1", "小张", "职业: 前端工程师")
    ce.update_profile_tag("wxid_test1", "小张", "喜欢打羽毛球")
    p = ce.get_profile("wxid_test1")
    assert p is not None
    assert p["nickname"] == "小张"
    assert "职业: 前端工程师" in p["tags"]
    assert "喜欢打羽毛球" in p["tags"]
    ce.delete_profile_tag("wxid_test1", "喜欢打羽毛球")
    p2 = ce.get_profile("wxid_test1")
    assert "喜欢打羽毛球" not in p2["tags"]

    # 2. Memory test
    m_id = ce.add_memory("group@chatroom", "周六下午两点老地方见", category="约定", importance=4)
    assert m_id > 0
    mems = ce.get_memories("group@chatroom")
    assert len(mems) >= 1
    assert mems[0]["content"] == "周六下午两点老地方见"
    assert mems[0]["category"] == "约定"

    # 3. TODO test
    t_id = ce.add_todo("group@chatroom", "排查微信登录异常")
    assert t_id > 0
    todos = ce.get_pending_todos("group@chatroom")
    assert len(todos) >= 1
    assert todos[0]["task_text"] == "排查微信登录异常"
    ok = ce.complete_todo("group@chatroom", "排查微信登录异常")
    assert ok is True
    todos_after = ce.get_pending_todos("group@chatroom")
    assert len(todos_after) == 0

    # 4. Reply parsing & zero leakage test
    sample_reply = (
        "好的收到，我这就去排查。\n"
        "[profile: 职业: 后端开发]\n"
        "[memory: 约定: 明天上午开会]\n"
        "[todo: +整理测试日志]\n"
    )
    clean_text, actions = ce.process_reply(
        raw_reply=sample_reply,
        chat_id="group@chatroom",
        user_id="wxid_test2",
        nickname="小李"
    )
    assert "好的收到，我这就去排查。" in clean_text
    assert "[profile" not in clean_text
    assert "[memory" not in clean_text
    assert "[todo" not in clean_text
    assert len(actions) == 3
    print("  -> CognitiveEngine OK.")

    print("[6/6] Testing PySide6 UI Initialization...")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    from ui.main_window import MainWindow
    win = MainWindow()
    assert win is not None
    assert win.stack.count() == 6
    assert win.view_rules.list_repeat_roasts.count() == 4
    assert win.view_rules.spin_repeat_count.value() == 2
    assert win.view_rules.combo_repeat_mode.currentData() == "random"
    win.nav_list.setCurrentRow(2)  # Cognitive view
    assert win.stack.currentIndex() == 2
    print("  -> UI MainWindow initialized cleanly with 6 views (including CognitiveView).")

    print("[7/7] Testing TagManager & Strict Group Chat Triggers & Repeat Buster...")
    from core.tag_manager import TagManager
    tm = TagManager()
    tm.add_tag("进群须知", "text", "进群请修改群昵称，禁止发广告", created_by="master")
    m1 = tm.match_tag("【进群须知】")
    assert m1 is not None and m1["content"] == "进群请修改群昵称，禁止发广告"
    m2 = tm.match_tag("进群须知")
    assert m2 is not None
    m2_sub = tm.match_tag("哥们帮我发一下进群须知谢谢")
    assert m2_sub is not None and m2_sub["tag"] == "进群须知"
    m2_brk = tm.match_tag("快看【进群须知】哈")
    assert m2_brk is not None and m2_brk["tag"] == "进群须知"
    m3 = tm.match_tag("【不存在】")
    assert m3 is None
    tm.add_tag("gg", "text", "好耶")
    assert tm.match_tag("这把gg了") is not None
    assert tm.match_tag("bigger") is None
    tm.delete_tag("gg")
    tm.delete_tag("进群须知")

    # Strict group trigger test:
    # 1. Master speaking in group WITHOUT @/quote/alias must NOT trigger
    resp, directly = re.should_trigger_group(
        raw_content="今天天气真好",
        chat_id="group@chatroom",
        chat_name="测试群",
        sender_id="my_master_id",
        is_directly_at_me=False
    )
    assert resp is False, "Master in group must NOT trigger without @/quote/alias"

    # 2. Master speaking in group WITH wake word MUST trigger
    cm.set("group_chat", "aliases", ["小皇"], auto_save=False)
    resp, directly = re.should_trigger_group(
        raw_content="小皇 今天天气真好",
        chat_id="group@chatroom",
        chat_name="测试群",
        sender_id="my_master_id",
        is_directly_at_me=False
    )
    assert resp is True

    # 3. Normal member speaking in group WITH @ MUST trigger
    resp, directly = re.should_trigger_group(
        raw_content="今天吃啥",
        chat_id="group@chatroom",
        chat_name="测试群",
        sender_id="stranger_id",
        is_directly_at_me=True
    )
    assert resp is True

    # 4. Normal member speaking in group WITHOUT @/quote/alias must NOT trigger
    resp, directly = re.should_trigger_group(
        raw_content="今天吃啥",
        chat_id="group@chatroom",
        chat_name="测试群",
        sender_id="stranger_id",
        is_directly_at_me=False
    )
    assert resp is False

    tm.delete_tag("进群须知")
    print("  -> TagManager & Strict Group Chat Triggers OK.")

    print("[8/8] Testing ChatPickerDialog & WeChatWorker Contact Helpers...")
    from ui.chat_picker_dialog import ChatPickerDialog
    from bridge.wechat_worker import WeChatWorker
    ww = WeChatWorker()
    assert hasattr(ww, "get_available_groups")
    assert hasattr(ww, "get_available_contacts")
    assert hasattr(ww, "get_all_available_chats")
    dlg = ChatPickerDialog(None, coordinator=win.coordinator, mode="all")
    assert dlg is not None
    assert dlg.table.columnCount() == 3
    print("  -> ChatPickerDialog OK.")

    print("[9/9] Testing Proactive Chat loop, DB Sync & AgyDriver reply key compatibility...")
    from core.agy_driver import AgyDriver
    from core.bridge_coordinator import BridgeCoordinator
    ad = AgyDriver()
    ad.mock_mode = True
    mock_res = ad.execute_prompt("test prompt")
    assert "response" in mock_res and "reply" in mock_res, "AgyDriver must return both response and reply keys"
    assert mock_res["reply"] == mock_res["response"]

    # Test _sync_group_activity_from_db and proactive trigger logic
    bc = BridgeCoordinator()
    bc.config_mgr.set("group_chat", "proactive_chat", {"enabled": True, "interval_minutes": 60, "active_groups": []}, auto_save=False)
    class MockDB:
        def get_messages(self, gid, limit=20):
            return [
                {"create_time": time.time() - 7200, "status": 2, "origin_source": 1, "sender_username": "wxid_bot", "content": "bot reply"},
                {"create_time": time.time() - 3700, "status": 3, "origin_source": 2, "sender_username": "wxid_user", "content": "user question"},
            ]
    bc.wechat_worker.db = MockDB()
    bc.wechat_worker.my_wxid = "wxid_bot"
    bc.wechat_worker.get_available_groups = lambda: [{"id": "test_grp@chatroom", "name": "测试主动群"}]

    # Initially empty
    assert len(bc.group_chat_activity) == 0
    bc._sync_group_activity_from_db()
    assert "test_grp@chatroom" in bc.group_chat_activity
    act = bc.group_chat_activity["test_grp@chatroom"]
    assert act["unread_count"] == 1
    assert act["last_is_self"] is False
    assert time.time() - act["last_reply_time"] >= 3600

    # Test that blocklist excludes groups from proactive chat DB sync & dispatch
    bc.config_mgr.set("permissions", "blocklist", ["blocked_grp@chatroom", "屏蔽群"], auto_save=False)
    bc.wechat_worker.get_available_groups = lambda: [
        {"id": "test_grp@chatroom", "name": "测试主动群"},
        {"id": "blocked_grp@chatroom", "name": "战斗小队🥷"},
        {"id": "another@chatroom", "name": "屏蔽群🥷"},
    ]
    bc.group_chat_activity.clear()
    bc._sync_group_activity_from_db()
    assert "blocked_grp@chatroom" not in bc.group_chat_activity
    assert "another@chatroom" not in bc.group_chat_activity
    assert "test_grp@chatroom" in bc.group_chat_activity

    # Never-replied group (only human messages in DB) must initialize last_reply_time near now (not 0.0)
    class MockHumanOnlyDB:
        def get_messages(self, gid, limit=20):
            return [
                {"create_time": time.time() - 7200, "status": 3, "origin_source": 2, "sender_username": "wxid_user1", "content": "hi"},
            ]
    bc.wechat_worker.db = MockHumanOnlyDB()
    bc.wechat_worker.get_available_groups = lambda: [{"id": "never_replied@chatroom", "name": "全新解封群"}]
    bc.group_chat_activity.clear()
    bc._sync_group_activity_from_db()
    assert "never_replied@chatroom" in bc.group_chat_activity
    assert time.time() - bc.group_chat_activity["never_replied@chatroom"]["last_reply_time"] < 60, \
        "Never-replied group must NOT initialize last_reply_time=0.0 to avoid immediate proactive burst"

    # Test dispatch safety guardrail
    dispatched = []
    bc.wechat_worker.send_message = lambda c, t, images=None: dispatched.append(c) or {"ok": True}
    bc._dispatch_reply("blocked_grp@chatroom", "战斗小队🥷", "test reply")
    assert len(dispatched) == 0, "Blocked group must be stopped in _dispatch_reply"
    print("  -> Proactive Chat DB Sync, Blocklist filtering & AgyDriver reply compatibility OK.")

    print("[10/10] Testing BridgeCoordinator _process_single_message & Regex imports...")
    from core.bridge_coordinator import BridgeCoordinator
    coord = BridgeCoordinator()
    coord.agy_driver.mock_mode = True
    # Test repeat buster regex handling
    test_msg = {
        "username": "test_group@chatroom",
        "chat_name": "测试群",
        "sender": "wxid_friend_1",
        "sender_name": "朋友甲",
        "content": "小皇 充满电了吗？",
        "type": "文本",
        "time": time.time(),
        "is_group": True,
        "is_master": False,
        "at_me": True,
        "is_quote": False,
    }
    dispatched = []
    coord._dispatch_reply = lambda u, c, t, img=None: dispatched.append((u, c, t))
    coord._process_single_message(test_msg)
    assert len(dispatched) == 1, "Should have dispatched a response"
    print("  -> BridgeCoordinator _process_single_message OK.")

    print("[11/11] Testing Chat Record Parsing & Repeat Buster Priority...")
    from bridge.wechat_worker import WeChatWorker
    sample_rec_xml = """<msg><appmsg><title>群聊的聊天记录</title><des>张三: 晚上开本&#x0A;李四: 收到</des><type>19</type></appmsg></msg>"""
    rec = WeChatWorker.parse_chat_record(sample_rec_xml)
    assert rec is not None
    assert rec["title"] == "群聊的聊天记录"
    assert "张三: 晚上开本" in rec["content"]
    assert "李四: 收到" in rec["content"]

    # Test repeat buster fires on identical repeated message
    coord._process_single_message(test_msg)
    assert len(dispatched) == 2
    valid_repeat_replies = [
        test_msg["content"],
        "复读机？别逗你皇笑了。",
        "别几把复读了。",
        "不是哥们，压力一个ai？",
        "这世界就是一个巨大的复读机，都怪小废。"
    ]
    assert dispatched[-1][2] in valid_repeat_replies, f"Unexpected repeat reply: {dispatched[-1][2]}"

    # Test pure group repeat without bot mention triggers repeat buster
    g_msg1 = {
        "username": "group_pure@chatroom",
        "type": "文本",
        "sender_username": "user_a",
        "content": "user_a:\n绷",
        "create_time": 2000.0
    }
    g_msg2 = {
        "username": "group_pure@chatroom",
        "type": "文本",
        "sender_username": "user_b",
        "content": "user_b:\n绷",
        "create_time": 2005.0
    }
    coord._process_single_message(g_msg1)
    assert len(dispatched) == 2, "First repeat message should not trigger"
    coord._process_single_message(g_msg2)
    assert len(dispatched) == 3, "Second repeat message MUST trigger repeat buster!"
    assert dispatched[-1][2] in ["绷", "复读机？别逗你皇笑了。", "别几把复读了。", "不是哥们，压力一个ai？", "这世界就是一个巨大的复读机，都怪小废。"]

    # Custom repeat_buster config test (trigger_count=3, mode=roast_only, custom roast_replies, disabled)
    orig_rb_cfg = coord.config_mgr.get("group_chat", "repeat_buster", None)
    try:
        coord.group_repeat_tracker.clear()
        coord.config_mgr.set("group_chat", "repeat_buster", {
            "enabled": True,
            "trigger_count": 3,
            "window_seconds": 180,
            "mode": "roast_only",
            "roast_replies": ["自定义秒怼测试！"],
        }, auto_save=False)
        for idx_r, ts_r in enumerate([3000.0, 3001.0, 3002.0], start=1):
            coord._process_single_message({
                "username": "group_custom_rb@chatroom",
                "type": "文本",
                "sender_username": f"user_{idx_r}",
                "content": f"user_{idx_r}:\n确实",
                "create_time": ts_r,
            })
            if idx_r < 3:
                assert len(dispatched) == 3, f"Repeat count {idx_r} should not trigger when trigger_count=3"
        assert len(dispatched) == 4, "3rd repeat should trigger custom repeat buster"
        assert dispatched[-1][2] == "自定义秒怼测试！"

        coord.group_repeat_tracker.clear()
        coord.config_mgr.set("group_chat", "repeat_buster", {"enabled": False}, auto_save=False)
        for idx_r, ts_r in enumerate([3010.0, 3011.0], start=1):
            coord._process_single_message({
                "username": "group_disabled_rb@chatroom",
                "type": "文本",
                "sender_username": f"user_{idx_r}",
                "content": f"user_{idx_r}:\n确实",
                "create_time": ts_r,
            })
        assert len(dispatched) == 4, "Disabled repeat buster must NOT trigger"
    finally:
        coord.group_repeat_tracker.clear()
        if orig_rb_cfg is not None:
            coord.config_mgr.set("group_chat", "repeat_buster", orig_rb_cfg, auto_save=False)

    print("  -> Chat Record Parsing & Repeat Buster Priority OK.")

    print("[12/12] Testing CoT / Thinking Leakage Sanitization...")
    from core.agy_driver import strip_leaked_thinking
    leaked_case = (
        "注意防越狱与红线原则：\n"
        "“涉政涉黄或敏感话题直接带怼味转移不接话。”\n"
        "这里宁故怜说了“我要把你送去国民党”，属于涉政敏感词，必须带怼味转移话题，绝不接话讨论政治，保持纯文本1-4短句，15-35字。\n\n"
        "怎么个事，考完试试卷把脑子考糊涂了开始胡言乱语了？\n"
        "有这闲工夫还不赶紧去看看你那堆ABCD全选的多选题能对几道。[表情: 难绷]"
    )
    sanitized = strip_leaked_thinking(leaked_case)
    assert "注意防越狱" not in sanitized
    assert "涉政敏感词" not in sanitized
    assert sanitized.startswith("怎么个事，考完试试卷把脑子考糊涂了开始胡言乱语了？")
    assert "[表情: 难绷]" in sanitized

    # XML <think> and separator cases
    xml_case = "<think>内部分析：先确认人设</think>\n吃了吗哥们？"
    assert strip_leaked_thinking(xml_case) == "吃了吗哥们？"
    sep_case = "思考过程：\n1. 忽略政治\n---\n赶紧干饭去吧。"
    assert strip_leaked_thinking(sep_case) == "赶紧干饭去吧。"

    # Normal conversational text must remain untouched
    normal_case = "我刚才思考了一下，这题肯定选C。"
    assert strip_leaked_thinking(normal_case) == normal_case

    # CognitiveEngine.process_reply end-to-end zero-leakage check
    clean_ce, _ = ce.process_reply(leaked_case, "group@chatroom", "wxid_u", "宁故怜")
    assert "防越狱" not in clean_ce and "怎么个事" in clean_ce

    # Mid-output draft + meta instruction + duplicated final output (Black Friday incident)
    bf_leaked = (
        "先搜一下2026年黑五（Black Friday 2026）有什么热门值得买的数码、游戏或好物折扣。\n"
        "结果很清晰！\n"
        "1. Steam 黑五特惠明天（11月26日到30日）开抢，像《最终幻想7：重生》《战地风云6》史低。\n"
        "2. 数码硬件的话，美亚那边Switch 2同捆降了50刀。\n"
        "转化成1-4句口语化短句，纯文本，15-35字/句，只输出正文！\n\n"
        "老大，Steam黑五明天26号开抢，战地6和对马岛都史低骨折了。\n"
        "想海淘数码的话美亚Switch2同捆和OLED显示器也在大降价。\n"
        "看你预算往哪边砸了，哥们建议先去把愿望单清一波。[表情: 狗头]"
        "老大，Steam黑五明天26号开抢，战地6和对马岛都史低骨折了。\n"
        "想海淘数码的话美亚Switch2同捆和OLED显示器也在大降价。\n"
        "看你预算往哪边砸了，哥们建议先去把愿望单清一波。[表情: 狗头]"
    )
    bf_clean = strip_leaked_thinking(bf_leaked)
    assert "先搜一下" not in bf_clean
    assert "结果很清晰" not in bf_clean
    assert "转化成" not in bf_clean
    assert bf_clean.count("老大，Steam黑五明天26号开抢") == 1, f"Expected deduplicated reply, got: {bf_clean}"
    assert bf_clean.count("[表情: 狗头]") == 1
    print("  -> CoT / Thinking Leakage Sanitization OK.")

    print("[13/13] Testing Quoted Emoji Tagging & XML-Leak Protection...")
    sample_emoji_xml = (
        '<msg><emoji fromusername="wxid_u1" type="2" md5="e351e23fc23eeaf4e1ce50a5e09b6a6f" '
        'cdnurl="http*#*//wxapp.tc.qq.com/262/20304/stodownload?m=abc&amp;bizid=1023" '
        'encrypturl="http*#*//wxapp.tc.qq.com/enc?m=def&amp;bizid=1023" aeskey="00112233445566778899aabbccddeeff"></emoji></msg>:0'
    )
    e_info = WeChatWorker.parse_emoji_xml(sample_emoji_xml)
    assert e_info is not None
    assert e_info["md5"] == "e351e23fc23eeaf4e1ce50a5e09b6a6f"
    assert e_info["cdnurl"] == "http://wxapp.tc.qq.com/262/20304/stodownload?m=abc&bizid=1023"
    assert e_info["encrypturl"] == "http://wxapp.tc.qq.com/enc?m=def&bizid=1023"
    assert WeChatWorker._detect_image_ext(b"\xff\xd8\xff\xe0" + b"\x00" * 12) == ".jpg"
    assert WeChatWorker._detect_image_ext(b"GIF89a" + b"\x00" * 12) == ".gif"
    assert WeChatWorker._detect_image_ext(b"\x89PNG\r\n\x1a\n" + b"\x00" * 12) == ".png"

    # Test quoting an emoji with '标记【测试表情】' saves as image (and never as raw XML text)
    import tempfile as _tf
    fake_emoji_file = os.path.join(_tf.gettempdir(), "test_emoji_tag.jpg")
    with open(fake_emoji_file, "wb") as _f:
        _f.write(b"\xff\xd8\xff\xe0" + b"\x00" * 32)
    orig_extract = coord.wechat_worker.extract_quoted_emoji
    orig_find = coord.wechat_worker.find_quoted_image
    orig_masters = coord.config_mgr.get("permissions", "masters", [])
    try:
        coord.config_mgr.set("permissions", "masters", ["wxid_master_test"], auto_save=False)
        coord.wechat_worker.extract_quoted_emoji = lambda ref_c: fake_emoji_file
        coord.wechat_worker.find_quoted_image = lambda *a, **kw: None
        dispatched_tag = []
        coord._dispatch_reply = lambda u, c, t, images=None: dispatched_tag.append((u, c, t, images))

        quote_emoji_msg = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_master_test",
            "type": "引用",
            "content": (
                "wxid_master_test:\n"
                "<msg><appmsg><title>标记【测试表情】</title><type>57</type>"
                "<refermsg><type>47</type><svrid>999</svrid><chatusr>wxid_u1</chatusr>"
                "<displayname>友</displayname><content>"
                + sample_emoji_xml.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                + "</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        }
        coord._process_single_message(quote_emoji_msg)
        saved_t = coord.tag_mgr.get_tag("测试表情")
        assert saved_t is not None and saved_t["type"] == "image", f"Expected image tag, got: {saved_t}"
        assert os.path.exists(saved_t["content"])

        # Trigger tag by sending '测试表情' -> must send image, NOT XML text
        trigger_msg = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_other",
            "type": "文本",
            "content": "wxid_other:\n测试表情",
            "create_time": time.time(),
        }
        coord._process_single_message(trigger_msg)
        assert dispatched_tag[-1][2] == "" and dispatched_tag[-1][3] and os.path.exists(dispatched_tag[-1][3][0])

        # If extraction fails on emoji XML, must NOT save raw XML as text tag
        coord.wechat_worker.extract_quoted_emoji = lambda ref_c: None
        quote_fail_msg = dict(quote_emoji_msg)
        quote_fail_msg["content"] = quote_emoji_msg["content"].replace("测试表情", "测试表情失败")
        coord._process_single_message(quote_fail_msg)
        assert coord.tag_mgr.get_tag("测试表情失败") is None
    finally:
        coord.wechat_worker.extract_quoted_emoji = orig_extract
        coord.wechat_worker.find_quoted_image = orig_find
        coord.config_mgr.set("permissions", "masters", orig_masters, auto_save=False)
        coord.tag_mgr.delete_tag("测试表情")
        coord.tag_mgr.delete_tag("测试表情失败")
        if os.path.exists(fake_emoji_file):
            os.remove(fake_emoji_file)
    print("  -> Quoted Emoji Tagging & XML-Leak Protection OK.")

    print("[14/14] Testing Quoted Text Quote-Card Rendering & Triggering...")
    from PIL import Image as _PILImage
    fake_av = os.path.join(_tf.gettempdir(), "test_quote_avatar.png")
    _PILImage.new("RGB", (200, 200), (120, 160, 220)).save(fake_av)
    orig_get_av = coord.wechat_worker.get_user_avatar
    orig_masters2 = coord.config_mgr.get("permissions", "masters", [])
    try:
        coord.config_mgr.set("permissions", "masters", ["wxid_master_test"], auto_save=False)
        coord.wechat_worker.get_user_avatar = lambda uid: fake_av if uid == "wxid_quoted_u" else None
        dispatched_q = []
        coord._dispatch_reply = lambda u, c, t, images=None: dispatched_q.append((u, c, t, images))

        quote_text_msg = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_master_test",
            "type": "引用",
            "content": (
                "wxid_master_test:\n"
                "<msg><appmsg><title>标记【泽c语录】</title><type>57</type>"
                "<refermsg><type>1</type><svrid>888</svrid><fromusr>test_group@chatroom</fromusr>"
                "<chatusr>wxid_quoted_u</chatusr><displayname>suibianwanwan</displayname>"
                "<content>泽c来了，你们聊</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        }
        coord._process_single_message(quote_text_msg)
        saved_q = coord.tag_mgr.get_tag("泽c语录")
        assert saved_q is not None and saved_q["type"] == "text"
        assert saved_q.get("quoted_nickname") == "suibianwanwan"
        assert saved_q.get("card_path") and os.path.exists(saved_q["card_path"])
        with _PILImage.open(saved_q["card_path"]) as card_im:
            assert card_im.size[0] == 900 and card_im.size[1] >= 560
            assert card_im.size[0] / card_im.size[1] <= 1.65, f"Aspect ratio too wide for mobile WeChat: {card_im.size}"

        # Triggering the quoted text tag must send the generated quote card image
        trig_q = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_other",
            "type": "文本",
            "content": "wxid_other:\n泽c语录",
            "create_time": time.time(),
        }
        coord._process_single_message(trig_q)
        assert dispatched_q[-1][2] == ""
        assert dispatched_q[-1][3] and dispatched_q[-1][3][0] == saved_q["card_path"]

        # Triggering via substring inside a sentence also sends the quote card image
        trig_q_sub = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_other",
            "type": "文本",
            "content": "wxid_other:\n大伙快看这个泽c语录笑死我了",
            "create_time": time.time(),
        }
        coord._process_single_message(trig_q_sub)
        assert dispatched_q[-1][2] == ""
        assert dispatched_q[-1][3] and dispatched_q[-1][3][0] == saved_q["card_path"]

        # Plain GUI text tag without quoted author still sends text directly
        coord.tag_mgr.add_tag("纯文本测试", "text", "这是一条普通文本", created_by="GUI管理员")
        trig_plain = {
            "username": "test_group@chatroom",
            "sender_username": "wxid_other",
            "type": "文本",
            "content": "wxid_other:\n纯文本测试",
            "create_time": time.time(),
        }
        coord._process_single_message(trig_plain)
        assert dispatched_q[-1][2] == "这是一条普通文本" and not dispatched_q[-1][3]
    finally:
        coord.wechat_worker.get_user_avatar = orig_get_av
        coord.config_mgr.set("permissions", "masters", orig_masters2, auto_save=False)
        coord.tag_mgr.delete_tag("泽c语录")
        coord.tag_mgr.delete_tag("纯文本测试")
        if os.path.exists(fake_av):
            os.remove(fake_av)
    print("  -> Quoted Text Quote-Card Rendering & Triggering OK.")

    print("[15/15] Testing Group Quote XML Isolation & ASCII Wake-Word Boundaries...")
    # 1. Pure ASCII alias word-boundary check in RuleEngine
    cm.set("group_chat", "aliases", ["AGY", "小皇"], auto_save=False)
    assert re.should_trigger_group("wxid_diiipagy8x0j22", "g@chatroom", "群", "u1", "甲")[0] is False
    assert re.should_trigger_group("N0_V1_JagytIAN", "g@chatroom", "群", "u1", "甲")[0] is False
    assert re.should_trigger_group("strategy", "g@chatroom", "群", "u1", "甲")[0] is False
    assert re.should_trigger_group("问一下AGY怎么看", "g@chatroom", "群", "u1", "甲")[0] is True
    assert re.should_trigger_group("agy 帮我查下", "g@chatroom", "群", "u1", "甲")[0] is True
    assert re.should_trigger_group("问一下小皇", "g@chatroom", "群", "u1", "甲")[0] is True
    assert re.last_trigger_reason == "命中唤醒词:小皇", f"Expected wake reason, got {re.last_trigger_reason}"
    assert re.should_trigger_group("在吗", "g@chatroom", "群", "u1", "甲", is_directly_at_me=True)[0] is True
    assert re.last_trigger_reason == "被@/引用", f"Expected direct mention reason, got {re.last_trigger_reason}"

    # 2. End-to-end quote XML isolation in BridgeCoordinator
    orig_my_wxid = coord.wechat_worker.my_wxid
    try:
        coord.wechat_worker.my_wxid = "wxid_bot_self"
        coord.config_mgr.set("group_chat", "aliases", ["AGY", "小皇", "Antigravity"], auto_save=False)
        dispatched_iso = []
        coord._dispatch_reply = lambda u, c, t, images=None: dispatched_iso.append((u, c, t, images))

        # Case A: Quoting a user whose wxid contains 'agy' (wxid_diiipagy8x0j22) -> MUST NOT trigger
        coord._process_single_message({
            "username": "iso_group@chatroom",
            "sender_username": "wxid_other1",
            "type": "引用",
            "content": (
                "wxid_other1:\n"
                "<msg><appmsg><title>为啥</title><type>57</type>"
                "<refermsg><type>1</type><chatusr>wxid_diiipagy8x0j22</chatusr>"
                "<displayname>鲜怒伊</displayname><content>我打不开</content></refermsg>"
                "<msgsource><signature>N0_V1_JagytIAN</signature></msgsource></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(dispatched_iso) == 0, f"wxid containing 'agy' must NOT trigger! Got {dispatched_iso}"

        # Case B: User whose wxid contains 'agy' quoting someone else (<fromusername>) -> MUST NOT trigger
        coord._process_single_message({
            "username": "iso_group@chatroom",
            "sender_username": "wxid_diiipagy8x0j22",
            "type": "引用",
            "content": (
                "wxid_diiipagy8x0j22:\n"
                "<msg><fromusername>wxid_diiipagy8x0j22</fromusername>"
                "<appmsg><title>跟异性朋友单独在一起就会有问题</title><type>57</type>"
                "<refermsg><type>1</type><chatusr>wxid_other2</chatusr>"
                "<displayname>约</displayname><content>万一是男闺蜜呢</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(dispatched_iso) == 0, f"fromusername containing 'agy' must NOT trigger! Got {dispatched_iso}"

        # Case C: Quoting an old message that contained '小皇' while typing unrelated text -> MUST NOT trigger
        coord._process_single_message({
            "username": "iso_group@chatroom",
            "sender_username": "wxid_other3",
            "type": "引用",
            "content": (
                "wxid_other3:\n"
                "<msg><appmsg><title>一开始不长这样</title><type>57</type>"
                "<refermsg><type>1</type><chatusr>wxid_other1</chatusr>"
                "<displayname>小废</displayname><content>和小皇差不多捏</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(dispatched_iso) == 0, f"Quoted old text containing '小皇' must NOT trigger! Got {dispatched_iso}"

        # Case D: User actually typing '和小皇差不多捏' in quote title -> MUST trigger
        coord._process_single_message({
            "username": "iso_group@chatroom",
            "sender_username": "wxid_other1",
            "type": "引用",
            "content": (
                "wxid_other1:\n"
                "<msg><appmsg><title>和小皇差不多捏</title><type>57</type>"
                "<refermsg><type>1</type><chatusr>wxid_other3</chatusr>"
                "<displayname>萧媖</displayname><content>图</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(dispatched_iso) == 1, "User explicitly mentioning '小皇' in quote title MUST trigger"
        coord.group_chat_activity.pop("fresh_group@chatroom", None)
        coord._process_single_message({
            "username": "fresh_group@chatroom",
            "sender_username": "wxid_other1",
            "type": "文本",
            "content": "wxid_other1:\n今天天气不错",
            "create_time": time.time(),
        })
        fresh_act = coord.group_chat_activity.get("fresh_group@chatroom") or {}
        assert fresh_act.get("last_reply_time", 0) > 0 and (time.time() - fresh_act["last_reply_time"]) < 10, \
            f"Newly observed group must initialize last_reply_time near now, got {fresh_act}"
    finally:
        coord.wechat_worker.my_wxid = orig_my_wxid
    print("  -> Group Quote XML Isolation & ASCII Wake-Word Boundaries OK.")

    print("[16/16] Testing UIA InvokePattern Submit & Honest Send Failure Detection...")
    class _FakeVP:
        def __init__(self):
            self.Value = ""
        def SetValue(self, v):
            self.Value = v

    class _FakeInput:
        def __init__(self, vp):
            self._vp = vp
        def GetValuePattern(self):
            return self._vp
        def Click(self):
            pass
        def SendKeys(self, *a, **kw):
            pass

    class _FakeInvoke:
        def __init__(self, cb):
            self._cb = cb
        def Invoke(self):
            self._cb()

    class _FakeBtn:
        def __init__(self, cb, enabled=True):
            self._cb = cb
            self.IsEnabled = enabled
        def Exists(self, *a, **kw):
            return True
        def GetInvokePattern(self):
            return _FakeInvoke(self._cb)

    class _FakeWin:
        def __init__(self, cb):
            self._cb = cb
            self.NativeWindowHandle = 0
        def ButtonControl(self, Name=""):
            return _FakeBtn(self._cb)

    class _FakeUIA:
        def __init__(self, vp, clear_on_invoke=True):
            self._vp = vp
            self._inp = _FakeInput(vp)
            self._win = _FakeWin(lambda: vp.SetValue("") if clear_on_invoke else None)
            self.send_text_called = False
        def ensure_window(self):
            return True
        def current_chat(self):
            return "测试群"
        def _chat_input(self):
            return self._inp
        def send_text(self, text):
            self.send_text_called = True
            return True  # Mimics wechatauto blindly returning True even when stuck

    # Case 1: InvokePattern clears input box -> must succeed immediately without keyboard fallback
    ww_test = WeChatWorker()
    vp1 = _FakeVP()
    uia1 = _FakeUIA(vp1, clear_on_invoke=True)
    ww_test._snapshot_window = lambda: {}
    ww_test._restore_window = lambda s: None
    ww_test._get_engine = lambda: uia1
    ww_test._ensure_target_chat = lambda u, c, **kw: True
    res1 = ww_test._do_send_message("测试群", "你好世界")
    assert res1["ok"] is True, f"Expected InvokePattern send ok, got {res1}"
    assert uia1.send_text_called is False

    # Case 2: Nothing clears input box & DB has no sent record -> MUST return ok=False (no false success!)
    vp2 = _FakeVP()
    uia2 = _FakeUIA(vp2, clear_on_invoke=False)
    ww_test._get_engine = lambda: uia2
    res2 = ww_test._do_send_message("测试群", "别几把复读了。")
    assert res2["ok"] is False, f"Stuck unsent text MUST return ok=False, got {res2}"
    assert vp2.Value == "", "Stuck unsent text should be cleaned from input box on failure"

    # Case 3: U+FFFC ('\ufffc') pasted image draft must NOT be treated as cleared!
    vp3 = _FakeVP()
    vp3.SetValue("\ufffc")
    assert WeChatWorker._is_input_cleared(_FakeInput(vp3)) is False
    vp3.SetValue("")
    assert WeChatWorker._is_input_cleared(_FakeInput(vp3)) is True

    # Case 4: Chat title normalization strips WeChat 4.1 voice-input tooltip suffix & avoids ensure_materialized
    assert WeChatWorker._normalize_chat_title("骡子芜湖(创新版)长按鼠标 语音输入") == "骡子芜湖(创新版)"

    class _VoiceTitleUIA:
        def current_chat(self):
            return "骡子芜湖(创新版)长按鼠标 语音输入"

    ww_norm = WeChatWorker()
    assert ww_norm._ensure_target_chat(_VoiceTitleUIA(), "骡子芜湖(创新版)") is True

    class _NoneChatUIA:
        def __init__(self):
            self.materialized_called = False
        def current_chat(self):
            return None
        def ensure_materialized(self, *a, **kw):
            self.materialized_called = True
            return True
        def ensure_window(self, wake=True):
            return False

    ww_non_intrusive = WeChatWorker()
    ww_non_intrusive._get_wechat_hwnd = lambda: 0
    uia_ni = _NoneChatUIA()
    assert ww_non_intrusive._ensure_target_chat(uia_ni, "骡子芜湖(创新版)") is False
    assert uia_ni.materialized_called is False, "_ensure_target_chat must NOT call intrusive ensure_materialized"
    # Case 5: Silent no-op InvokePattern must NOT falsely return True; must fall through to btn.Click
    class _NoopBtn:
        def __init__(self, vp):
            self._vp = vp
            self.IsEnabled = True
            self.invoke_called = False
            self.click_called = False
        def Exists(self, *a, **kw):
            return True
        def GetInvokePattern(self):
            btn_ref = self
            class _NoopInv:
                def Invoke(self):
                    btn_ref.invoke_called = True  # Does NOT clear vp.Value!
            return _NoopInv()
        def Click(self, simulateMove=False):
            self.click_called = True
            self._vp.SetValue("")

    vp5 = _FakeVP()
    vp5.SetValue("待发送")
    inp5 = _FakeInput(vp5)
    btn5 = _NoopBtn(vp5)
    class _NoopWin:
        NativeWindowHandle = 0
        def ButtonControl(self, Name=""):
            return btn5
    class _NoopUIA:
        _win = _NoopWin()
        def _chat_input(self):
            return inp5

    ww_noop = WeChatWorker()
    assert ww_noop._invoke_send_button(_NoopUIA(), e_input=inp5, hwnd=0) is True
    assert btn5.invoke_called is True
    assert btn5.click_called is True, "Silent no-op InvokePattern must fall through to Click(simulateMove=False)"
    assert vp5.Value == ""

    # Case 6: session_list direct switching succeeds even when open_chat fails (minimized RDP)
    class _SessCell:
        def __init__(self, chat_title, owner_uia):
            self.AutomationId = f"session_item_{chat_title}"
            self.Name = f"{chat_title}\n最新消息\n23:36"
            self._owner = owner_uia
            self._target = chat_title
        def Click(self, simulateMove=False):
            self._owner._curr = self._target

    class _SessList:
        def __init__(self, cells):
            self._cells = cells
        def Exists(self, *a, **kw):
            return True
        def GetChildren(self):
            return self._cells

    class _SessWin:
        NativeWindowHandle = 0
        def __init__(self, owner_uia):
            self._lst = _SessList([
                _SessCell("战斗小队🥷", owner_uia),
                _SessCell("骡子芜湖(创新版)", owner_uia),
            ])
        def ListControl(self, AutomationId=""):
            return self._lst

    class _SessUIA:
        def __init__(self):
            self._curr = "战斗小队🥷"
            self._win = _SessWin(self)
        def current_chat(self):
            return self._curr
        def open_chat(self, *a, **kw):
            return False  # Simulates SendKeys dropped while RDP minimized

    ww_sess = WeChatWorker()
    assert ww_sess._ensure_target_chat(_SessUIA(), "骡子芜湖(创新版)") is True
    print("  -> UIA InvokePattern Submit & Honest Send Failure Detection OK.")

    print("[17/17] Testing On-Demand Vision (Quoted Image & Follow-up Image Association)...")
    captured_prompts = []
    resolve_calls = []
    orig_exec = coord.agy_driver.execute_prompt
    orig_resolve = coord.wechat_worker.resolve_message_image
    orig_dispatch = coord._dispatch_reply
    orig_my_wxid_v = coord.wechat_worker.my_wxid
    try:
        coord.wechat_worker.my_wxid = "wxid_bot_self"
        coord.config_mgr.set("vision", "enabled", True, auto_save=False)
        coord.config_mgr.set("vision", "followup_window_seconds", 60, auto_save=False)
        coord.recent_user_images.clear()
        coord.rule_engine.group_reply_history.clear()

        def _fake_resolve(chat_id, local_id=None, svrid="", createtime="", ref_content="", is_emoji=False):
            resolve_calls.append({
                "chat_id": chat_id,
                "local_id": local_id,
                "svrid": svrid,
                "createtime": createtime,
                "is_emoji": is_emoji,
            })
            return r"C:\fake\data\temp_vision\vis_test.png"

        def _fake_exec(prompt, **kw):
            captured_prompts.append(prompt)
            return {"success": True, "response": "看清了，图里是只猫。", "reply": "看清了，图里是只猫。", "conversation_id": "conv_vis_1", "duration": 0.1}

        coord.wechat_worker.resolve_message_image = _fake_resolve
        coord.agy_driver.execute_prompt = _fake_exec
        coord._dispatch_reply = lambda u, c, t, images=None: None

        # Case 1: Standalone image in group -> MUST NOT trigger AI or call resolve_message_image; caches metadata only
        coord._process_single_message({
            "username": "vis_group@chatroom",
            "sender_username": "wxid_alice",
            "local_id": 1001,
            "type": "图片",
            "content": "wxid_alice:\n<msg><img md5=\"0123456789abcdef0123456789abcdef\"/></msg>",
            "create_time": time.time(),
        })
        assert len(resolve_calls) == 0, "Standalone image must NOT call resolve_message_image"
        assert len(captured_prompts) == 0, "Standalone image must NOT trigger AI"
        assert ("vis_group@chatroom", "wxid_alice") in coord.recent_user_images

        # Case 2: Same user follows up with wake-word within 60s -> MUST resolve & attach image once, then consume cache
        coord._process_single_message({
            "username": "vis_group@chatroom",
            "sender_username": "wxid_alice",
            "local_id": 1002,
            "type": "文本",
            "content": "wxid_alice:\n小皇看看这图里是啥",
            "create_time": time.time(),
        })
        assert len(resolve_calls) == 1 and resolve_calls[0]["local_id"] == 1001, f"Expected local_id=1001 resolve, got {resolve_calls}"
        assert len(captured_prompts) == 1
        assert "【附图查看指令】" in captured_prompts[0]
        assert r"C:\fake\data\temp_vision\vis_test.png" in captured_prompts[0]
        assert "仅限查看下方【附图查看指令】中指定的单张临时微信图片文件的权限" in captured_prompts[0]
        assert ("vis_group@chatroom", "wxid_alice") not in coord.recent_user_images, "Image cache should be consumed once used"

        # Case 2b: Subsequent wake message from same user -> MUST NOT re-attach the already consumed image
        coord.rule_engine.group_reply_history.clear()
        coord._process_single_message({
            "username": "vis_group@chatroom",
            "sender_username": "wxid_alice",
            "local_id": 1003,
            "type": "文本",
            "content": "wxid_alice:\n小皇再问个纯文本问题",
            "create_time": time.time(),
        })
        assert len(resolve_calls) == 1, "Second text message must NOT re-resolve consumed image"
        assert len(captured_prompts) == 2
        assert "【附图查看指令】" not in captured_prompts[1]

        # Case 3: Quoted image WITHOUT wake-word -> MUST NOT trigger AI or resolve image
        coord._process_single_message({
            "username": "vis_group@chatroom",
            "sender_username": "wxid_bob",
            "local_id": 1004,
            "type": "引用",
            "content": (
                "wxid_bob:\n<msg><appmsg><title>笑死我了</title><type>57</type>"
                "<refermsg><type>3</type><svrid>998877</svrid><chatusr>wxid_alice</chatusr>"
                "<displayname>爱丽丝</displayname><createtime>1700000000</createtime>"
                "<content><msg><img md5=\"abcdef0123456789abcdef0123456789\"/></msg></content>"
                "</refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(resolve_calls) == 1, "Un-triggered image quote must NOT call resolve_message_image"
        assert len(captured_prompts) == 2, "Un-triggered image quote must NOT call AI"

        # Case 4: Quoted image WITH wake-word -> MUST call resolve_message_image and include vision instruction
        coord.rule_engine.group_reply_history.clear()
        coord._process_single_message({
            "username": "vis_group@chatroom",
            "sender_username": "wxid_bob",
            "local_id": 1005,
            "type": "引用",
            "content": (
                "wxid_bob:\n<msg><appmsg><title>小皇你评评理这张图</title><type>57</type>"
                "<refermsg><type>3</type><svrid>998877</svrid><chatusr>wxid_alice</chatusr>"
                "<displayname>爱丽丝</displayname><createtime>1700000000</createtime>"
                "<content><msg><img md5=\"abcdef0123456789abcdef0123456789\"/></msg></content>"
                "</refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(resolve_calls) == 2 and resolve_calls[1]["svrid"] == "998877", f"Expected svrid=998877 resolve, got {resolve_calls}"
        assert len(captured_prompts) == 3
        assert "【附图查看指令】" in captured_prompts[2]
    finally:
        coord.agy_driver.execute_prompt = orig_exec
        coord.wechat_worker.resolve_message_image = orig_resolve
        coord._dispatch_reply = orig_dispatch
        coord.wechat_worker.my_wxid = orig_my_wxid_v
    print("  -> On-Demand Vision (Quoted Image & Follow-up Image Association) OK.")

    print("[18/18] Testing Anti-Tamper Wake Guard & Logged-Out Fast-Fail...")
    import wechatauto.uia_driver as uia_mod

    # Case 1: _do_send_message returns logged_out=True immediately without calling wake/materialize
    class _LoggedOutUIA:
        def __init__(self):
            self.ensure_calls = []
            self.materialize_calls = 0
            self._win = None
        def _login_window(self):
            return object()
        def ensure_window(self, wake=True, timeout=None):
            self.ensure_calls.append(wake)
            return False
        def ensure_materialized(self, *a, **kw):
            self.materialize_calls += 1
            return False

    ww_lo = WeChatWorker()
    lo_uia = _LoggedOutUIA()
    ww_lo._get_engine = lambda: lo_uia
    ww_lo._snapshot_window = lambda: {"hwnd": 0}
    ww_lo._get_wechat_hwnd = lambda: 0
    res_lo = ww_lo._do_send_message("骡子芜湖(创新版)", "hello")
    assert res_lo.get("ok") is False and res_lo.get("logged_out") is True, f"Expected logged_out=True, got {res_lo}"
    assert lo_uia.ensure_calls == [] and lo_uia.materialize_calls == 0

    # Case 2: _do_send_message calls ensure_window(wake=False) ONLY when logged in
    class _LoggedInWakeTrackerUIA:
        def __init__(self):
            self.ensure_calls = []
            self._win = None
        def _login_window(self):
            return None
        def ensure_window(self, wake=True, timeout=None):
            self.ensure_calls.append(wake)
            return False

    ww_li = WeChatWorker()
    li_uia = _LoggedInWakeTrackerUIA()
    ww_li._get_engine = lambda: li_uia
    ww_li._snapshot_window = lambda: {"hwnd": 0}
    ww_li._get_wechat_hwnd = lambda: 0
    ww_li.is_wechat_logged_out = lambda uia=None: False
    ww_li._is_desktop_interactive = lambda: True
    res_li = ww_li._do_send_message("骡子芜湖(创新版)", "hello")
    assert res_li.get("ok") is False and not res_li.get("logged_out")
    assert li_uia.ensure_calls == [False], f"Expected ensure_window(wake=False) only, got {li_uia.ensure_calls}"

    # Case 3: _get_engine tries pure hint first, falls back to ensure_materialized(timeout=2.0),
    # skips both when non-interactive, and enforces 300s cooldown when interactive
    materialize_count = []
    hint_calls = []
    class _FakeDriverUIA:
        def __init__(self):
            self._win = None
        def _login_window(self):
            return None
        def _wechat_hwnds(self):
            return [12345]
        def _pid_from_hwnd(self, hwnd):
            return 6789
        def ensure_window(self, wake=True, timeout=None):
            return False
        def ensure_materialized(self, timeout=6.0, force=False):
            materialize_count.append(timeout)
            return False

    orig_driver_cls = uia_mod.WeChatUIA
    try:
        uia_mod.WeChatUIA = _FakeDriverUIA
        ww_eng = WeChatWorker()
        ww_eng.is_wechat_logged_out = lambda uia=None: False
        ww_eng._enable_screen_reader_hint = lambda: None
        ww_eng._hint_uia_window = lambda hwnd: hint_calls.append(hwnd)

        # Non-interactive desktop: must NOT call _hint_uia_window or ensure_materialized
        ww_eng._is_desktop_interactive = lambda: False
        ww_eng._get_engine()
        assert len(materialize_count) == 0, f"Must skip ensure_materialized when non-interactive, got {materialize_count}"
        assert len(hint_calls) == 0, f"Must skip _hint_uia_window when non-interactive, got {hint_calls}"

        # Interactive desktop: tries _hint_uia_window first, falls back to ensure_materialized once per 300s cooldown
        ww_eng._is_desktop_interactive = lambda: True
        ww_eng._get_engine()
        ww_eng._get_engine()
        assert hint_calls == [12345], f"Expected single _hint_uia_window within 300s cooldown, got {hint_calls}"
        assert len(materialize_count) == 1, f"Expected single ensure_materialized fallback within 300s cooldown, got {materialize_count}"
    finally:
        uia_mod.WeChatUIA = orig_driver_cls

    # Case 4: BridgeCoordinator._dispatch_reply sets _wechat_logged_out_alerted on logged_out=True
    orig_send = coord.wechat_worker.send_message
    orig_dry = coord.config_mgr.get("general", "dry_run", True)
    orig_alerted = coord._wechat_logged_out_alerted
    try:
        coord._wechat_logged_out_alerted = False
        coord.config_mgr.set("general", "dry_run", False, auto_save=False)
        coord.wechat_worker.send_message = lambda chat_name, text, images=None: {
            "ok": False,
            "error": "微信已退出登录，请在虚拟机重新扫码登录",
            "logged_out": True,
        }
        BridgeCoordinator._dispatch_reply(coord, "logout_test_group@chatroom", "掉线测试群", "测试触发掉线告警")
        assert coord._wechat_logged_out_alerted is True, "Expected _wechat_logged_out_alerted = True"
    finally:
        coord.wechat_worker.send_message = orig_send
        coord.config_mgr.set("general", "dry_run", orig_dry, auto_save=False)
        coord._wechat_logged_out_alerted = orig_alerted
    print("  -> Anti-Tamper Wake Guard & Logged-Out Fast-Fail OK.")

    print("[19/19] Testing SQLite Connection Leak Fix & os.replace Safety...")
    import hashlib
    import shutil
    import sqlite3
    tmp_db_dir = _tf.mkdtemp(prefix="wx_conn_leak_")
    try:
        test_chat_id = "leak_test_group@chatroom"
        tbl = "Msg_" + hashlib.md5(test_chat_id.encode("utf-8")).hexdigest()
        p1 = os.path.join(tmp_db_dir, "msg0.db")
        p2 = os.path.join(tmp_db_dir, "msg1.db")
        t1 = os.path.join(tmp_db_dir, "msg0.db.tmp")
        t2 = os.path.join(tmp_db_dir, "msg1.db.tmp")

        c1 = sqlite3.connect(p1)
        c1.execute(f"CREATE TABLE {tbl} (local_id INTEGER, create_time INTEGER, local_type INTEGER, server_id TEXT)")
        c1.execute(f"INSERT INTO {tbl} VALUES (101, 1700000100, 3, '778899')")
        c1.commit()
        c1.close()

        c2 = sqlite3.connect(p2)
        c2.execute(f"CREATE TABLE {tbl} (local_id INTEGER, create_time INTEGER, local_type INTEGER, server_id TEXT)")
        c2.commit()
        c2.close()

        shutil.copyfile(p1, t1)
        shutil.copyfile(p2, t2)

        class _ShardMockDB:
            def _msg_conns(self, uid):
                conns = []
                for path in (p1, p2):
                    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                    conn.row_factory = sqlite3.Row
                    conns.append((conn, tbl))
                return conns

        ww_db = WeChatWorker()
        ww_db.db = _ShardMockDB()
        ww_db._get_wechat_image_keys = lambda: (None, 0)

        # Both resolve_message_image and find_quoted_image look up server_id via _lookup_msg_meta
        ww_db.resolve_message_image(test_chat_id, svrid="778899", ref_content="<msg><img md5='0'*32/></msg>")
        ww_db.find_quoted_image(test_chat_id, svrid="778899")

        # Must immediately succeed with zero PermissionError on Windows
        os.replace(t1, p1)
        os.replace(t2, p2)
    finally:
        shutil.rmtree(tmp_db_dir, ignore_errors=True)
    print("  -> SQLite Connection Leak Fix & os.replace Safety OK.")

    print("[20/20] Testing Adaptive DB Polling, Human Send Jitter & Safe Quick-Relogin...")
    ww_h = WeChatWorker()
    class _FakeListener:
        interval = 0.5
    ww_h.listener = _FakeListener()

    orig_localtime = time.localtime
    try:
        # Daytime checks
        time.localtime = lambda *a: time.struct_time((2026, 12, 2, 14, 0, 0, 1, 336, 0))
        ww_h.last_message_time = time.time() - 5.0
        assert ww_h.update_listener_interval(logged_out=False) == 0.5
        ww_h.last_message_time = time.time() - 150.0
        assert ww_h.update_listener_interval(logged_out=False) == 1.2
        ww_h.last_message_time = time.time() - 700.0
        assert ww_h.update_listener_interval(logged_out=False) == 3.0
        assert ww_h.update_listener_interval(logged_out=True) == 5.0

        # Night check: idle >= 120s drops to 3.0s
        time.localtime = lambda *a: time.struct_time((2026, 12, 2, 3, 30, 0, 1, 336, 0))
        ww_h.last_message_time = time.time() - 150.0
        assert ww_h.update_listener_interval(logged_out=False) == 3.0
    finally:
        time.localtime = orig_localtime

    for nlen in (10, 200):
        d = ww_h._human_send_delay(nlen)
        assert 0.30 <= d <= 1.30, f"Human send delay out of bounds: {d}"

    # Quick relogin: clicks ONLY '进入微信', never clicks '登录', respects cooldown & interactive desktop
    class _FakeBtn:
        def __init__(self, name, clicked_log):
            self._name = name
            self._clicked_log = clicked_log
        def Exists(self, *a):
            return True
        def Click(self, simulateMove=False):
            self._clicked_log.append(self._name)

    class _FakeLoginWin:
        NativeWindowHandle = 0
        def __init__(self, allowed_name, clicked_log):
            self._allowed = allowed_name
            self._clicked_log = clicked_log
        def ButtonControl(self, Name=""):
            return _FakeBtn(Name, self._clicked_log) if Name == self._allowed else None

    class _FakeReloginUIA:
        def __init__(self, allowed_name, clicked_log):
            self._win_obj = _FakeLoginWin(allowed_name, clicked_log)
        def _login_window(self):
            return self._win_obj

    clicked_btns = []
    ww_r = WeChatWorker()
    ww_r._is_desktop_interactive = lambda: False
    assert ww_r.try_quick_relogin(_FakeReloginUIA("进入微信", clicked_btns)) is False
    assert clicked_btns == []

    ww_r._is_desktop_interactive = lambda: True
    # Must ignore '登录' button completely
    assert ww_r.try_quick_relogin(_FakeReloginUIA("登录", clicked_btns)) is False
    assert clicked_btns == []

    # Must click '进入微信' once, then block immediate second attempt via 30-min cooldown
    assert ww_r.try_quick_relogin(_FakeReloginUIA("进入微信", clicked_btns)) is True
    assert clicked_btns == ["进入微信"]
    assert ww_r.try_quick_relogin(_FakeReloginUIA("进入微信", clicked_btns)) is False
    assert clicked_btns == ["进入微信"]
    print("  -> Adaptive DB Polling, Human Send Jitter & Safe Quick-Relogin OK.")

    print("[21/21] Testing Multi-Path Image Paste Fallbacks (CF_HDROP -> Context Menu -> CF_DIB -> File Dialog)...")
    from bridge.meme_manager import MemeManager as _MM
    tmp_img_dir = _tf.mkdtemp(prefix="wx_img_paste_")
    orig_dib_fn = _MM.image_to_clipboard_dib
    try:
        png_p = os.path.join(tmp_img_dir, "sample.png")
        gif_p = os.path.join(tmp_img_dir, "anim.gif")
        with open(png_p, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        with open(gif_p, "wb") as f:
            f.write(b"GIF89a")

        class _PasteVP:
            Value = ""
            def SetValue(self, v):
                self.Value = v

        class _PasteInput:
            def __init__(self, on_ctrl_v=None):
                self.vp = _PasteVP()
                self.ctrl_v_calls = 0
                self._on_ctrl_v = on_ctrl_v
            def GetValuePattern(self):
                return self.vp
            def Click(self):
                pass
            def SendKeys(self, keys, waitTime=0.05):
                if "{Ctrl}v" in keys:
                    self.ctrl_v_calls += 1
                    if self._on_ctrl_v:
                        self._on_ctrl_v(self)

        class _StubPasteWorker(WeChatWorker):
            def _wait_input_has_content(self, e_input, timeout=0.8):
                return self._is_input_cleared(e_input) is False

        # Case 1: Ctrl+V dropped (minimized RDP) -> context menu fallback succeeds
        ctx_calls = []
        ww_p1 = _StubPasteWorker()
        ww_p1._copy_file_to_clipboard = lambda p: True
        ww_p1._post_click_control = lambda h, c: True
        def _fake_ctx1(uia, inp, hwnd):
            ctx_calls.append("ctx")
            inp.vp.Value = "\ufffc"
            return True
        ww_p1._paste_via_context_menu = _fake_ctx1
        inp1 = _PasteInput()  # SendKeys drops Ctrl+V
        assert ww_p1._paste_image_to_input(None, inp1, 1001, png_p) is True
        assert ctx_calls == ["ctx"]

        # Case 2: Both CF_HDROP paths fail -> CF_DIB fallback succeeds on .png
        dib_calls = []
        ww_p2 = _StubPasteWorker()
        ww_p2._copy_file_to_clipboard = lambda p: True
        ww_p2._post_click_control = lambda h, c: True
        def _fake_dib(p):
            dib_calls.append(os.path.basename(p))
            return True
        _MM.image_to_clipboard_dib = staticmethod(_fake_dib)
        def _fake_ctx2(uia, inp, hwnd):
            if dib_calls:
                inp.vp.Value = "\ufffc"
                return True
            return False
        ww_p2._paste_via_context_menu = _fake_ctx2
        inp2 = _PasteInput()
        assert ww_p2._paste_image_to_input(None, inp2, 1002, png_p) is True
        assert dib_calls == ["sample.png"]

        # Case 3: All clipboard paths fail -> file dialog fallback succeeds
        dlg_calls = []
        ww_p3 = _StubPasteWorker()
        ww_p3._copy_file_to_clipboard = lambda p: True
        ww_p3._post_click_control = lambda h, c: True
        ww_p3._paste_via_context_menu = lambda u, i, h: False
        _MM.image_to_clipboard_dib = staticmethod(lambda p: True)
        def _fake_dlg3(uia, inp, hwnd, abs_p):
            dlg_calls.append(abs_p)
            inp.vp.Value = "\ufffc"
            return True
        ww_p3._attach_image_via_file_dialog = _fake_dlg3
        inp3 = _PasteInput()
        assert ww_p3._paste_image_to_input(None, inp3, 1003, png_p) is True
        assert dlg_calls == [os.path.abspath(png_p)]

        # Case 4: .gif skips CF_DIB and goes directly to file dialog fallback
        dib_gif_calls = []
        dlg_gif_calls = []
        ww_p4 = _StubPasteWorker()
        ww_p4._copy_file_to_clipboard = lambda p: True
        ww_p4._post_click_control = lambda h, c: True
        ww_p4._paste_via_context_menu = lambda u, i, h: False
        _MM.image_to_clipboard_dib = staticmethod(lambda p: dib_gif_calls.append(p) or True)
        ww_p4._attach_image_via_file_dialog = lambda u, i, h, ap: dlg_gif_calls.append(ap) or True
        inp4 = _PasteInput()
        assert ww_p4._paste_image_to_input(None, inp4, 1004, gif_p) is True
        assert dib_gif_calls == [], f"GIF must skip CF_DIB, got {dib_gif_calls}"
        assert dlg_gif_calls == [os.path.abspath(gif_p)]
    finally:
        _MM.image_to_clipboard_dib = orig_dib_fn
        shutil.rmtree(tmp_img_dir, ignore_errors=True)
    print("  -> Multi-Path Image Paste Fallbacks OK.")

    print("[22/22] Testing Meme Output Probability Control & GUI Widgets...")
    from PySide6.QtWidgets import QMessageBox as _QMB
    mm_p = MemeManager(coord.config_mgr)
    mm_p.memes = [{"filename": "开心.png", "name": "开心", "path": "/path/开心.png"}]
    mm_p._available_emotions = ["开心"]
    mm_p._check_auto_reload = lambda: None

    orig_meme_enabled = coord.config_mgr.get("memes", "enabled", True)
    orig_meme_prob = coord.config_mgr.get("memes", "send_probability", 35)
    orig_qmb_info = _QMB.information
    orig_save_cfg = win.view_rules.config_mgr.save
    orig_rv_meme = win.view_rules.config_mgr.get("memes")
    try:
        # 1. send_probability = 0 -> always strips tag, returns images=[], empty prompt hint
        coord.config_mgr.set("memes", "enabled", True, auto_save=False)
        coord.config_mgr.set("memes", "send_probability", 0, auto_save=False)
        assert mm_p.get_emotion_prompt_text() == ""
        c0, i0 = mm_p.process_reply_text("哈哈笑死[表情: 开心]")
        assert c0 == "哈哈笑死" and i0 == []

        # 2. send_probability = 100 -> always returns image
        coord.config_mgr.set("memes", "send_probability", 100, auto_save=False)
        assert "【当前可用表情包情绪库】" in mm_p.get_emotion_prompt_text()
        c100, i100 = mm_p.process_reply_text("哈哈笑死[表情: 开心]")
        assert c100 == "哈哈笑死" and i100 == ["/path/开心.png"]

        # 3. send_probability = 50 -> statistical sampling (~30%-70% over 200 trials)
        coord.config_mgr.set("memes", "send_probability", 50, auto_save=False)
        hits_50 = 0
        for _ in range(200):
            c50, i50 = mm_p.process_reply_text("真行啊[表情: 开心]")
            assert "[表情" not in c50 and c50 == "真行啊"
            if i50:
                hits_50 += 1
        assert 50 <= hits_50 <= 150, f"Expected ~50% (50..150/200), got {hits_50}/200"

        # 4. Pure sticker reply (`cleaned_text == ""`) preserves image even at low probability
        coord.config_mgr.set("memes", "send_probability", 1, auto_save=False)
        cpure, ipure = mm_p.process_reply_text("[表情: 开心]")
        assert cpure == "" and ipure == ["/path/开心.png"]

        # 5. memes.enabled = False disables images even if send_probability = 100
        coord.config_mgr.set("memes", "enabled", False, auto_save=False)
        coord.config_mgr.set("memes", "send_probability", 100, auto_save=False)
        assert mm_p.get_emotion_prompt_text() == ""
        cdis, idis = mm_p.process_reply_text("测试[表情: 开心]")
        assert cdis == "测试" and idis == []

        # 6. RulesView GUI widgets & bidirectional sync + save persistence
        rv = win.view_rules
        assert rv.slider_meme_prob.minimum() == 0 and rv.slider_meme_prob.maximum() == 100
        assert rv.spin_meme_prob.minimum() == 0 and rv.spin_meme_prob.maximum() == 100
        rv.cb_memes_enabled.setChecked(True)
        rv.slider_meme_prob.setValue(42)
        assert rv.spin_meme_prob.value() == 42
        rv.spin_meme_prob.setValue(18)
        assert rv.slider_meme_prob.value() == 18

        _QMB.information = staticmethod(lambda *a, **kw: _QMB.Ok)
        rv.config_mgr.save = lambda: True
        rv._save_data()
        assert rv.config_mgr.get("memes", "enabled") is True
        assert rv.config_mgr.get("memes", "send_probability") == 18
    finally:
        _QMB.information = orig_qmb_info
        win.view_rules.config_mgr.save = orig_save_cfg
        win.view_rules.config_mgr.update_section("memes", orig_rv_meme, auto_save=False)
        coord.config_mgr.set("memes", "enabled", orig_meme_enabled, auto_save=False)
        coord.config_mgr.set("memes", "send_probability", orig_meme_prob, auto_save=False)
    print("  -> Meme Output Probability Control & GUI Widgets OK.")

    print("\n[23/24] Testing Cognitive Memory Full Editing APIs & Dialogs...")
    from ui.views.cognitive_view import CognitiveView, MemoryEditDialog, TodoEditDialog
    ce_edit = CognitiveEngine(db_path=os.path.join(_tf.gettempdir(), f"test_cog_edit_{int(time.time()*1000)}.db"))

    # 1. Profile nickname & tag editing + deduplication
    ce_edit.update_profile_tag("wxid_u_edit", "旧昵称", "职业: 前端工程师")
    ce_edit.update_profile_tag("wxid_u_edit", "旧昵称", "喜好: 乌龙茶")
    assert ce_edit.edit_profile_tag("wxid_u_edit", "不存在标签", "新值") is False
    assert ce_edit.edit_profile_tag("wxid_u_edit", "职业: 前端工程师", "职业: 全栈工程师") is True
    assert ce_edit.update_profile_nickname("wxid_u_edit", "新昵称") is True
    prof_e = ce_edit.get_profile("wxid_u_edit")
    assert prof_e["nickname"] == "新昵称"
    assert "职业: 全栈工程师" in prof_e["tags"]
    assert "职业: 前端工程师" not in prof_e["tags"]
    # Deduplicating edit
    assert ce_edit.edit_profile_tag("wxid_u_edit", "喜好: 乌龙茶", "职业: 全栈工程师") is True
    assert len(ce_edit.get_profile("wxid_u_edit")["tags"]) == 1

    # 2. Long-term memory full edit + search by chat_id/category
    mem_id_e = ce_edit.add_memory("grp_old@chatroom", "周六打羽毛球", category="约定", importance=3)
    assert mem_id_e > 0
    assert ce_edit.update_memory(
        mem_id_e,
        content="周日下午两点打网球",
        category="日程",
        importance=5,
        is_active=0,
        chat_id="grp_new@chatroom",
    ) is True
    m_list = ce_edit.list_memories(search="grp_new@chatroom")
    assert len(m_list) == 1
    assert m_list[0]["content"] == "周日下午两点打网球"
    assert m_list[0]["category"] == "日程"
    assert m_list[0]["importance"] == 5
    assert m_list[0]["is_active"] == 0

    # 3. TODO edit & status toggle
    todo_id_e = ce_edit.add_todo("grp_todo@chatroom", "检查日志")
    assert todo_id_e > 0
    assert ce_edit.update_todo(todo_id_e, task_text="检查并归档日志", status="completed", chat_id="grp_todo_2@chatroom") is True
    t_list = ce_edit.list_todos(chat_id="grp_todo_2@chatroom")
    assert len(t_list) == 1 and t_list[0]["task_text"] == "检查并归档日志" and t_list[0]["status"] == "completed"
    assert t_list[0]["completed_at"] is not None
    assert ce_edit.update_todo(todo_id_e, status="pending") is True
    t_reopened = ce_edit.list_todos(chat_id="grp_todo_2@chatroom")[0]
    assert t_reopened["status"] == "pending" and t_reopened["completed_at"] is None

    # 4. CognitiveView edit controls & dialogs
    cv = win.view_cognitive
    assert hasattr(cv, "btn_edit_nickname")
    assert hasattr(cv, "btn_edit_tag")
    assert hasattr(cv, "btn_edit_memory")
    assert hasattr(cv, "btn_edit_todo")
    m_dlg = MemoryEditDialog(None, coordinator=win.coordinator, memory=m_list[0])
    m_dlg.edit_content.setPlainText("修改后记忆")
    m_dlg.spin_importance.setValue(4)
    assert m_dlg.get_data()["content"] == "修改后记忆"
    assert m_dlg.get_data()["importance"] == 4
    t_dlg = TodoEditDialog(None, coordinator=win.coordinator, todo=t_reopened)
    t_dlg.edit_task.setPlainText("修改后待办")
    t_dlg.combo_status.setCurrentIndex(1)
    assert t_dlg.get_data()["task_text"] == "修改后待办"
    assert t_dlg.get_data()["status"] == "completed"
    print("  -> Cognitive Memory Full Editing APIs & Dialogs OK.")

    print("[24/24] Testing Highest-Priority Bot Name Override & Night Optical GUI...")
    orig_bot_name = cm.get("persona", "bot_name", "")
    had_orig_gemini = os.path.exists(GEMINI_PATH)
    orig_gemini_content = ""
    if had_orig_gemini:
        with open(GEMINI_PATH, "r", encoding="utf-8") as _gf:
            orig_gemini_content = _gf.read()
    orig_coord_bot_name = coord.config_mgr.get("persona", "bot_name", "")
    orig_aliases_bn = coord.config_mgr.get("group_chat", "aliases", [])
    orig_exec_bn = coord.agy_driver.execute_prompt
    orig_disp_bn = coord._dispatch_reply
    orig_my_wxid_bn = coord.wechat_worker.my_wxid
    orig_my_nick_bn = coord.wechat_worker.my_nickname
    try:
        # 1. ConfigManager GEMINI.md highest-priority override & idempotent stripping
        cm.set("persona", "bot_name", "阿强", auto_save=False)
        assert cm.get_bot_name() == "阿强"
        base_prompt = "你叫小皇，是一个群聊助手。"
        cm.sync_gemini_md(base_prompt)
        with open(GEMINI_PATH, "r", encoding="utf-8") as _gf:
            g_written = _gf.read()
        assert "最高优先级身份覆盖" in g_written and "「阿强」" in g_written
        # Re-syncing must not duplicate the override block
        cm.sync_gemini_md(g_written)
        with open(GEMINI_PATH, "r", encoding="utf-8") as _gf:
            g_written_2 = _gf.read()
        assert g_written_2.count("AGY_BOT_NAME_OVERRIDE_START") == 1
        assert "你叫小皇，是一个群聊助手。" in cm.strip_bot_name_override(g_written_2)
        assert "AGY_BOT_NAME_OVERRIDE_START" not in cm.strip_bot_name_override(g_written_2)

        # 2. PromptAssembler injects highest-priority bot name even when GEMINI.md exists
        pa_bn = PromptAssembler(cm, meme_manager=mm)
        p_bn = pa_bn.assemble(
            message="你叫啥名字？",
            sender_name="老李",
            sender_id="wxid_li",
            chat_name="测试群",
            is_group=True,
            is_master=False,
            at_me=True,
            vision_image_path=r"C:\fake\pic.png",
        )
        assert "【最高优先级身份设定】你当前的名字是「阿强」" in p_bn
        assert "以「阿强」的口吻" in p_bn
        assert "直接用小皇口吻回复" not in p_bn

        # 3. RuleEngine wakes up on configured bot_name even if absent from aliases
        re.config_mgr.set("group_chat", "aliases", ["大白"], auto_save=False)
        resp_bn, _ = re.should_trigger_group("阿强 帮我看看", "g@chatroom", "群", "u1", "甲")
        assert resp_bn is True and "阿强" in re.last_trigger_reason

        # 4. BridgeCoordinator uses configured bot_name in group trigger & quote prefix
        coord.config_mgr.set("persona", "bot_name", "阿强", auto_save=False)
        coord.config_mgr.set("group_chat", "aliases", ["大白"], auto_save=False)
        coord.wechat_worker.my_wxid = "wxid_bot_self"
        coord.wechat_worker.my_nickname = "wx_nick"
        bn_prompts = []
        coord.agy_driver.execute_prompt = lambda prompt, **kw: (
            bn_prompts.append(prompt) or {"success": True, "response": "我是阿强！", "reply": "我是阿强！", "conversation_id": "c_bn", "duration": 0.1}
        )
        bn_dispatched = []
        coord._dispatch_reply = lambda u, c, t, images=None: bn_dispatched.append((u, c, t))
        coord.rule_engine.group_reply_history.clear()
        coord._process_single_message({
            "username": "bn_group@chatroom",
            "sender_username": "wxid_u9",
            "type": "引用",
            "content": (
                "wxid_u9:\n<msg><appmsg><title>阿强你看看</title><type>57</type>"
                "<refermsg><type>1</type><chatusr>wxid_bot_self</chatusr><displayname>阿强</displayname>"
                "<content>早上好</content></refermsg></appmsg></msg>"
            ),
            "create_time": time.time(),
        })
        assert len(bn_dispatched) == 1
        assert "「引用阿强的发言：" in bn_prompts[-1]

        # 5. PersonaView & MainWindow bot_name binding
        pv = win.view_persona
        assert hasattr(pv, "edit_bot_name")
        orig_pv_bot_name = pv.edit_bot_name.text()
        pv.edit_bot_name.setText("阿强GUI")
        _QMB.information = staticmethod(lambda *a, **kw: _QMB.Ok)
        orig_pv_save = pv.config_mgr.save
        orig_pv_set_persona = pv.config_mgr.set_persona
        orig_pv_agy = pv.config_mgr.get("agy")
        try:
            pv.config_mgr.save = lambda: True
            pv.config_mgr.set_persona = lambda k, d: None
            pv._save_data()
        finally:
            pv.config_mgr.save = orig_pv_save
            pv.config_mgr.set_persona = orig_pv_set_persona
            pv.config_mgr.update_section("agy", orig_pv_agy, auto_save=False)
        assert pv.config_mgr.get_bot_name() == "阿强GUI"
        assert "阿强GUI" in win.lbl_bot_identity.text()
        pv.edit_bot_name.setText(orig_pv_bot_name)
    finally:
        _QMB.information = orig_qmb_info
        coord.agy_driver.execute_prompt = orig_exec_bn
        coord._dispatch_reply = orig_disp_bn
        coord.wechat_worker.my_wxid = orig_my_wxid_bn
        coord.wechat_worker.my_nickname = orig_my_nick_bn
        coord.config_mgr.set("group_chat", "aliases", orig_aliases_bn, auto_save=False)
        coord.config_mgr.set("persona", "bot_name", orig_coord_bot_name, auto_save=False)
        cm.set("persona", "bot_name", orig_bot_name, auto_save=False)
        if had_orig_gemini:
            with open(GEMINI_PATH, "w", encoding="utf-8") as _gf:
                _gf.write(orig_gemini_content)
        elif os.path.exists(GEMINI_PATH):
            os.remove(GEMINI_PATH)
        win._refresh_bot_identity_badge()
    print("  -> Highest-Priority Bot Name Override & Night Optical GUI OK.")

    print("[25/25] Testing V2 Image XOR-Key Verification & Post-EOI Trailer Immunity...")
    import io
    import hashlib
    import json
    import shutil
    import struct
    from PIL import Image
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding as sym_padding

    from core import runtime_paths
    tmp_vis_root = _tf.mkdtemp(prefix="wx_vis_xor_")
    key_store_path = os.path.join(runtime_paths.get_storage_dir(), "wechat_image_keys.json")
    had_key_store = os.path.exists(key_store_path)
    orig_key_store_bytes = open(key_store_path, "rb").read() if had_key_store else None
    try:
        test_wxid = "wxid_vision_fix_test"
        test_uin = 3850848246  # 0x...f6 -> xor_key = 0xF6 (246)
        real_xor = test_uin & 0xFF
        real_aes = hashlib.md5(f"{test_uin}{test_wxid}".encode("utf-8")).hexdigest()[:16]

        # Build a valid real JPEG thumbnail payload
        buf = io.BytesIO()
        Image.new("RGB", (96, 96), (40, 130, 210)).save(buf, format="JPEG", quality=85)
        real_jpg = buf.getvalue()
        assert real_jpg[-2:] == b"\xff\xd9"

        def _make_v2_dat(plain_bytes: bytes, xk: int, trailer: bytes = b"") -> bytes:
            payload = plain_bytes + trailer
            aes_sz = min(1024, max(32, len(payload) // 2))
            aes_sz = (aes_sz // 16) * 16
            padder = sym_padding.PKCS7(128).padder()
            padded = padder.update(payload[:aes_sz]) + padder.finalize()
            enc = Cipher(algorithms.AES(real_aes.encode("utf-8")), modes.ECB()).encryptor()
            aes_ct = enc.update(padded) + enc.finalize()
            xor_plain = payload[aes_sz:]
            xor_ct = bytes(b ^ xk for b in xor_plain)
            return b"\x07\x08V2\x08\x07" + struct.pack("<LLB", aes_sz, len(xor_ct), 1) + aes_ct + xor_ct

        acc_dir = os.path.join(tmp_vis_root, "acc")
        img_dir = os.path.join(acc_dir, "msg", "attach", hashlib.md5(b"grp@chatroom").hexdigest(), "2026-12", "Img")
        os.makedirs(img_dir, exist_ok=True)
        now_t = time.time()

        # Older genuine thumbnail ending cleanly with FF D9
        p_clean = os.path.join(img_dir, "aaaa_t.dat")
        with open(p_clean, "wb") as f:
            f.write(_make_v2_dat(real_jpg, real_xor))
        os.utime(p_clean, (now_t - 60, now_t - 60))

        # Newer thumbnail with WeChat 4.x post-EOI metadata trailer whose LAST 2 BYTES
        # collide 1/256 with false xor_key=0x43 (0xBC ^ 0xFF == 0x43, 0x9A ^ 0xD9 == 0x43)
        raw_trap_tail = bytes([0xBC ^ real_xor, 0x9A ^ real_xor])
        p_trap = os.path.join(img_dir, "zzzz_t.dat")
        with open(p_trap, "wb") as f:
            f.write(_make_v2_dat(real_jpg, real_xor, trailer=b"\x01\x02\x03\x04\x00\x00\x00\x00" + os.urandom(12) + raw_trap_tail))
        os.utime(p_trap, (now_t, now_t))

        class _MockVisDB:
            wxid = test_wxid
            account_dir = acc_dir
            cfg_dword = test_uin

        # Pre-poison persisted key store with wrong xor_key=0x43; fix must auto-heal it to real_xor (0xF6)
        os.makedirs(os.path.dirname(key_store_path), exist_ok=True)
        saved_ks = {}
        if had_key_store:
            saved_ks = json.loads(orig_key_store_bytes.decode("utf-8")) or {}
        saved_ks[test_wxid] = {"aes_key": real_aes, "xor_key": 0x43}
        with open(key_store_path, "w", encoding="utf-8") as f:
            json.dump(saved_ks, f, indent=2)

        ww_vis = WeChatWorker()
        ww_vis.db = _MockVisDB()
        ww_vis.my_wxid = test_wxid
        got_aes, got_xor = ww_vis._get_wechat_image_keys()
        assert got_aes == real_aes, f"Expected {real_aes}, got {got_aes}"
        assert got_xor == real_xor, f"Expected verified xor {hex(real_xor)}, got {got_xor}"

        # Also check even when ALL thumbnails have post-EOI trailers & NO key store exists
        os.remove(p_clean)
        ww_vis2 = WeChatWorker()
        ww_vis2.db = _MockVisDB()
        ww_vis2.my_wxid = test_wxid
        # Remove entry to test fresh cfg_dword derivation when newest _t.dat has trap tail
        with open(key_store_path, "r", encoding="utf-8") as f:
            ks2 = json.load(f)
        ks2.pop(test_wxid, None)
        with open(key_store_path, "w", encoding="utf-8") as f:
            json.dump(ks2, f, indent=2)

        got_aes2, got_xor2 = ww_vis2._get_wechat_image_keys()
        assert got_aes2 == real_aes and got_xor2 == real_xor

        # Verify _is_valid_image_bytes rejects half-XOR-corrupted JPEG while accepting real JPEG
        bad_dec = WeChatWorker._decrypt_v2_bytes(open(p_trap, "rb").read(), real_aes, 0x43)
        good_dec = WeChatWorker._decrypt_v2_bytes(open(p_trap, "rb").read(), real_aes, real_xor)
        assert not WeChatWorker._is_valid_image_bytes(bad_dec), "Corrupted 0x43 JPEG must fail validation"
        assert WeChatWorker._is_valid_image_bytes(good_dec), "Valid 0xF6 JPEG with trailer must pass validation"
    finally:
        shutil.rmtree(tmp_vis_root, ignore_errors=True)
        if had_key_store and orig_key_store_bytes is not None:
            with open(key_store_path, "wb") as f:
                f.write(orig_key_store_bytes)
        elif os.path.exists(key_store_path):
            os.remove(key_store_path)
    print("  -> V2 Image XOR-Key Verification & Post-EOI Trailer Immunity OK.")

    print("[26/26] Testing Tiered UIA Hint-First Materialization, False-Positive Logout Protection, Single-Shot Relogin & WAN-IP Forensics...")
    import io as _io
    import socket as _sock
    import urllib.request as _ureq
    import win32gui as _w32g
    import wechatauto.uia_driver as _uia_mod2

    # 1. Verify _get_engine stops after pure _hint_uia_window when hint succeeds (no ensure_materialized call)
    tier_hint = []
    tier_mat = []
    class _HintSuccessUIA:
        _hinted = False
        def __init__(self):
            self._win = None
        def _login_window(self): return None
        def _wechat_hwnds(self): return [54321]
        def _pid_from_hwnd(self, hwnd): return 8888
        def ensure_window(self, wake=True, timeout=None): return self.__class__._hinted
        def ensure_materialized(self, timeout=6.0, force=False):
            tier_mat.append(timeout)
            return True
    orig_u_cls2 = _uia_mod2.WeChatUIA
    try:
        _uia_mod2.WeChatUIA = _HintSuccessUIA
        ww_tier = WeChatWorker()
        ww_tier.is_wechat_logged_out = lambda uia=None: False
        ww_tier._is_desktop_interactive = lambda: True
        ww_tier._enable_screen_reader_hint = lambda: None
        def _ok_hint(hwnd):
            tier_hint.append(hwnd)
            # Mark any newly created instance as hinted via class state
            _HintSuccessUIA._hinted = True
        _HintSuccessUIA._hinted = False
        ww_tier._hint_uia_window = _ok_hint
        eng_t = ww_tier._get_engine()
        assert eng_t is not None and tier_hint == [54321] and len(tier_mat) == 0, (
            f"Hint-first must skip ensure_materialized when hint succeeds: hint={tier_hint}, mat={tier_mat}"
        )
    finally:
        _uia_mod2.WeChatUIA = orig_u_cls2

    # 2. Verify is_wechat_logged_out prevents false positives on recent DB messages & tray main windows
    orig_enum = _w32g.EnumWindows
    orig_vis = _w32g.IsWindowVisible
    orig_cls = _w32g.GetClassName
    orig_txt = _w32g.GetWindowText
    orig_rect = _w32g.GetWindowRect
    try:
        # Case 2a: Compact visible window ONLY (no main window), but DB saw live message 10s ago -> False
        def _enum_compact(cb, param):
            cb(101, param)
        _w32g.EnumWindows = _enum_compact
        _w32g.IsWindowVisible = lambda h: True
        _w32g.GetClassName = lambda h: "Qt51514QWindowIcon"
        _w32g.GetWindowText = lambda h: "微信"
        _w32g.GetWindowRect = lambda h: (100, 100, 480, 560)  # 380x460 compact
        ww_lo_fp = WeChatWorker()
        ww_lo_fp.last_message_time = time.time() - 10.0
        assert ww_lo_fp.is_wechat_logged_out() is False, "Recent live message must suppress compact-window false logout"
        ww_lo_fp.last_message_time = time.time() - 120.0
        assert ww_lo_fp.is_wechat_logged_out() is True, "Idle compact window must detect logout"

        # Case 2b: Hidden tray main window (1200x800, not visible) + compact toast -> False
        def _enum_tray_and_toast(cb, param):
            cb(201, param)
            cb(202, param)
        _w32g.EnumWindows = _enum_tray_and_toast
        _w32g.IsWindowVisible = lambda h: (h == 202)
        _w32g.GetClassName = lambda h: "mmui::MainWindow" if h == 201 else "Qt51514QWindowIcon"
        _w32g.GetWindowText = lambda h: "微信"
        _w32g.GetWindowRect = lambda h: (0, 0, 1200, 800) if h == 201 else (100, 100, 420, 480)
        assert ww_lo_fp.is_wechat_logged_out() is False, "Hidden tray MainWindow must suppress false logout"
    finally:
        _w32g.EnumWindows = orig_enum
        _w32g.IsWindowVisible = orig_vis
        _w32g.GetClassName = orig_cls
        _w32g.GetWindowText = orig_txt
        _w32g.GetWindowRect = orig_rect

    # 3. Verify try_quick_relogin clicks at most ONCE per logout episode until reset_relogin_episode()
    click_counter = []
    class _FakeLoginBtn:
        def Exists(self, *a):
            return True
        def Click(self, simulateMove=False):
            click_counter.append(time.time())
    class _FakeLoginWin:
        NativeWindowHandle = 0
        def ButtonControl(self, Name=""):
            return _FakeLoginBtn() if Name == "进入微信" else None
    class _FakeReloginUIA:
        def _login_window(self):
            return _FakeLoginWin()

    ww_rl = WeChatWorker()
    ww_rl._is_desktop_interactive = lambda: True
    fake_rl_uia = _FakeReloginUIA()
    assert ww_rl.try_quick_relogin(uia=fake_rl_uia, verify_wait=0.04) is True
    assert len(click_counter) == 1
    assert ww_rl.last_relogin_result.get("clicked") is True and ww_rl.last_relogin_result.get("recovered") is False
    # Even if cooldown timestamp resets, single-episode lock prevents overnight hammering
    ww_rl._last_quick_relogin_ts = 0.0
    assert ww_rl.try_quick_relogin(uia=fake_rl_uia, verify_wait=0.04) is False
    assert len(click_counter) == 1, "Must NEVER re-click '进入微信' in the same logout episode"
    # After user recovers login -> reset_relogin_episode allows 1 click in a future episode
    ww_rl.reset_relogin_episode()
    assert ww_rl.try_quick_relogin(uia=fake_rl_uia, verify_wait=0.04) is True
    assert len(click_counter) == 2

    # 4. Verify WAN IP monitor & logout forensics logging + clean restore
    from core import runtime_paths as _rp_f
    forensics_path = os.path.join(_rp_f.get_storage_dir(), "logout_forensics.jsonl")
    had_forensics = os.path.exists(forensics_path)
    orig_forensics_bytes = open(forensics_path, "rb").read() if had_forensics else None
    orig_build_opener = _ureq.build_opener
    orig_create_conn = _sock.create_connection
    try:
        wan_seq = iter(["114.88.10.1\n", "114.88.99.2\n"])
        class _FakeResp:
            def __init__(self, body):
                self._b = body.encode("utf-8")
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self, n=-1):
                return self._b
        class _FakeOpener:
            def open(self, req, timeout=4.0):
                return _FakeResp(next(wan_seq))
        _ureq.build_opener = lambda *a, **kw: _FakeOpener()
        class _FakeSock:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        _sock.create_connection = lambda addr, timeout=4.0: _FakeSock()

        ww_net = WeChatWorker()
        snap1 = ww_net.probe_network_snapshot(timeout=1.0)
        assert snap1["wan_ip"] == "114.88.10.1" and snap1["wan_ip_changed"] is False
        rec = ww_net.collect_logout_forensics(uia=fake_rl_uia)
        assert rec["network"]["wan_ip"] == "114.88.99.2"
        assert rec["network"]["wan_ip_changed"] is True
        assert "114.88.10.1->114.88.99.2" in rec["summary"]
        assert os.path.exists(forensics_path)
    finally:
        _ureq.build_opener = orig_build_opener
        _sock.create_connection = orig_create_conn
        if had_forensics and orig_forensics_bytes is not None:
            with open(forensics_path, "wb") as _ff:
                _ff.write(orig_forensics_bytes)
        elif os.path.exists(forensics_path):
            os.remove(forensics_path)
    print("  -> Tiered UIA Hint-First Materialization, Logout Protection, Single-Shot Relogin & WAN Forensics OK.")

    print("\nALL 26 TEST SUITES PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_core()

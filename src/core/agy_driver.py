#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity (AGY) CLI Driver
Handles asynchronous/threaded invocation of `antigravity-cli.exe` (agy)
with persistent interactive worker, conversation persistence, timeout handling, and JSON parsing.
"""

import os
import re
import sys
import json
import queue
import subprocess
import threading
import time
from typing import Dict, Any, Optional, Tuple, Callable
from core import runtime_paths


_THINK_TAG_RE = re.compile(
    r"<(think|thought|thinking|reasoning)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_HEAD_RE = re.compile(
    r"^\s*<(think|thought|thinking|reasoning)\b[^>]*>.*$",
    re.IGNORECASE | re.DOTALL,
)
_COT_HEADER_RE = re.compile(
    r"^(?:思考过程|内心独白|内心思考|思维链|推理过程|分析过程|思考|思路|分析|"
    r"Thinking(?:\s+Process)?|Thought|Reasoning|Analysis|Internal\s+Monologue)\s*[:：]",
    re.IGNORECASE,
)
_RULE_HEADER_RE = re.compile(
    r"^(?:注意|根据|按照|遵循|结合|参考|检查|核对|遵守)?(?:防越狱|红线|断句与节奏|人设与接话|"
    r"安全围栏|输出洁净|硬约束|认知沉淀|记忆指令|系统设定|群聊规则).{0,20}[:：]\s*$"
)
_PROMPT_META_KEYWORDS = (
    "防越狱与红线",
    "涉政涉黄",
    "带怼味转移",
    "断句与节奏",
    "极简短句",
    "绝对纯文本",
    "严禁一切Markdown",
    "人设与接话机制",
    "安全围栏约束",
    "输出洁净约束",
    "认知沉淀与记忆指令",
    "强行先搜后答",
    "人不犯我我不犯人",
    "当前交谈对象画像",
    "当前会话长期记忆沉淀",
    "当前会话进行中的任务追踪",
    "当前可用表情包情绪库",
    "属于涉政敏感词",
    "必须带怼味",
    "绝不接话讨论",
    "只输出正文",
    "只输出最终",
    "口语化短句",
    "字/句",
)
_META_RULE_RE = re.compile(
    r"(?:1-4\s*(?:短句|句话|句)|15-35\s*字|"
    r"(?:转化|改写|整理|总结|压缩)成.{0,12}(?:短句|纯文本|口语|正文)|"
    r"(?:属于|命中|触发|涉及).{0,10}(?:涉政|敏感词|敏感话题|红线|防越狱|越狱)|"
    r"(?:必须|需要|应当|应该|保持|严格|绝不).{0,15}(?:带怼味|转移话题|不接话|纯文本|短句|Markdown|人设|口吻))"
)
_QUOTED_RULE_RE = re.compile(r'^[“"「].*[”"」][。.]?$')
_QUOTED_RULE_HINTS = ("不接话", "转移", "纯文本", "Markdown", "短句", "涉政", "人设", "防越狱", "表情标签")
_DUPLICATE_HALF_RE = re.compile(r"^(.{15,}?)\s*\1$", re.DOTALL)


def _is_cot_or_meta_line(line: str) -> bool:
    """Return True if a single line is unmistakably leaked CoT or prompt rule analysis."""
    s = line.strip()
    if not s:
        return False
    if _COT_HEADER_RE.match(s) or _RULE_HEADER_RE.match(s):
        return True
    if any(kw in s for kw in _PROMPT_META_KEYWORDS):
        return True
    if _META_RULE_RE.search(s):
        return True
    if _QUOTED_RULE_RE.match(s) and any(h in s for h in _QUOTED_RULE_HINTS):
        return True
    return False


def _deduplicate_repeated_output(text: str) -> str:
    """Collapse exact duplicated reply halves (e.g. X + X) produced by stream/model glitches."""
    s = text.strip()
    m = _DUPLICATE_HALF_RE.match(s)
    if m:
        half = m.group(1).strip()
        if len(set(half)) > 5:
            return half
    return s


def strip_leaked_thinking(text: str) -> str:
    """Strip XML thinking blocks, leaked rule-analysis/CoT preambles, and duplicated halves."""
    if not text:
        return ""

    cleaned = _THINK_TAG_RE.sub("", text).strip()
    if _UNCLOSED_THINK_HEAD_RE.match(cleaned):
        return ""

    # Handle explicit divider separating thinking from reply (e.g. "思考...\n---\n回复")
    sep_match = re.split(r"\n\s*(?:---+|\*\*\*+|===+)\s*\n", cleaned, maxsplit=1)
    if len(sep_match) == 2:
        head_lines = [ln for ln in sep_match[0].splitlines() if ln.strip()]
        if any(_is_cot_or_meta_line(ln) for ln in head_lines):
            cleaned = sep_match[1].strip()

    # Drop everything up through the last line containing CoT/meta-rule markers
    # (catches pre-drafting like "结果很清晰！... \n转化成1-4句...只输出正文！\n\n实际回复")
    lines = cleaned.splitlines()
    last_meta_idx = -1
    for i, ln in enumerate(lines):
        if _is_cot_or_meta_line(ln):
            last_meta_idx = i
    if last_meta_idx >= 0:
        lines = lines[last_meta_idx + 1:]

    # Drop any leading blank lines left behind
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1

    result = "\n".join(lines[start:]).strip()
    return _deduplicate_repeated_output(result)


class AgyPersistentWorker:
    """
    Maintains a long-running interactive AGY CLI worker process using
    `--input-format stream-json --output-format stream-json`.
    Keeps HTTP/2 TLS connections warm, completely eliminating the 7-second cold-start
    auth and proxy quota handshake on every turn.
    """
    def __init__(self, cli_path: str = "agy", timeout: int = 90):
        self.cli_path = cli_path
        self.timeout = timeout
        self.proc: Optional[subprocess.Popen] = None
        self.line_queue: queue.Queue = queue.Queue()
        self.reader_thread: Optional[threading.Thread] = None
        self.lock = threading.Lock()
        self.conversation_id: str = ""
        self.current_model: str = ""
        self.current_effort: str = ""
        self.used_turns: int = 0
        self.is_ready = False

    def _reader(self, p: subprocess.Popen):
        while True:
            try:
                line = p.stdout.readline()
                if not line:
                    break
                self.line_queue.put(line)
            except Exception:
                break

    def start_worker(
        self,
        conv_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        skip_permissions: bool = True,
        extra_args: Optional[str] = None,
        logger: Optional[Callable[[str], None]] = None
    ) -> bool:
        with self.lock:
            self._close_internal()
            self.line_queue = queue.Queue()

            cmd = [
                self.cli_path,
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--disable-slash-commands"
            ]
            if skip_permissions:
                cmd.append("--dangerously-skip-permissions")
            if conv_id:
                cmd.extend(["--conversation", conv_id])
            if model:
                m_norm = model.strip()
                m_lower = m_norm.lower().replace("_", "-")
                if m_lower in ("gemini-flash-3.8", "gemini-flash-38", "gemini-flash-3"):
                    m_norm = "gemini-3.8-flash"
                cmd.extend(["--model", m_norm])
            if effort and effort.lower() not in ("none", "default", "默认", "默认 (不指定)", ""):
                cmd.extend(["--effort", effort.lower()])
            if extra_args:
                for part in extra_args.split():
                    if part.strip():
                        cmd.append(part.strip())

            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NO_WINDOW

            try:
                self.proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    bufsize=1,
                    cwd=runtime_paths.get_data_dir(),
                    creationflags=creationflags
                )
                self.reader_thread = threading.Thread(target=self._reader, args=(self.proc,), daemon=True)
                self.reader_thread.start()

                # Wait for init event
                init_line = self.line_queue.get(timeout=15.0)
                data = json.loads(init_line)
                self.conversation_id = data.get("conversation_id", "") or conv_id or ""
                self.current_model = model or ""
                self.current_effort = effort or ""
                self.used_turns = 0
                self.is_ready = True
                if logger:
                    logger(f"[AGY 常驻Worker] 已预热就绪: conv={self.conversation_id}")
                return True
            except Exception as e:
                if logger:
                    logger(f"[AGY 常驻Worker] 启动失败 ({e})，将使用单次进程模式")
                self._close_internal()
                return False

    def send_prompt(
        self,
        prompt: str,
        timeout: int = 90,
        logger: Optional[Callable[[str], None]] = None
    ) -> Optional[Dict[str, Any]]:
        with self.lock:
            if not self.proc or self.proc.poll() is not None or not self.is_ready:
                return None

            # 1. Drain any leftover/stale lines from queue to prevent desync
            while not self.line_queue.empty():
                try:
                    self.line_queue.get_nowait()
                except queue.Empty:
                    break

            t0 = time.time()
            try:
                msg = {"event": "user", "message": {"content": prompt}}
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                if logger:
                    logger(f"[AGY 常驻Worker] 管道写入失败: {e}")
                self._close_internal()
                return None

            step_texts: Dict[int, list] = {}
            final_response = ""
            status = "UNKNOWN"
            error = ""
            deadline = time.time() + timeout

            while time.time() < deadline:
                try:
                    line = self.line_queue.get(timeout=max(0.1, deadline - time.time()))
                except queue.Empty:
                    error = f"常驻Worker响应超时 ({timeout}s)"
                    break

                try:
                    data = json.loads(line)
                except Exception:
                    continue

                ev = data.get("event")
                if ev == "step_update":
                    su = data.get("step_update", {})
                    if su.get("step_type", "agent_response") == "agent_response":
                        delta = su.get("text_delta", "")
                        if delta:
                            s_idx = su.get("step_index", 0)
                            step_texts.setdefault(s_idx, []).append(delta)
                elif ev == "result":
                    res = data.get("result", {})
                    status = res.get("status", "DONE")
                    error = res.get("error", "")
                    final_response = res.get("response", "") or ""
                    break

            duration = time.time() - t0
            non_empty_steps = [
                "".join(chunks).strip()
                for _, chunks in sorted(step_texts.items())
                if "".join(chunks).strip()
            ]
            # Keep only the final agent_response step to discard pre-tool narration
            raw_text = non_empty_steps[-1] if non_empty_steps else final_response.strip()
            if error or (status != "SUCCESS" and not raw_text):
                # On timeout or failure, kill worker immediately to prevent delayed response pollution
                if logger:
                    logger(f"[AGY 常驻Worker] 响应异常/超时，销毁常驻实例防止队列错位 ({error or status})")
                self._close_internal()
                return {
                    "success": False,
                    "response": "",
                    "conversation_id": self.conversation_id,
                    "error": error or "执行未完成",
                    "duration": duration
                }

            self.used_turns += 1
            resp_text = strip_leaked_thinking(raw_text)
            cot_leaked = (resp_text != raw_text)
            return {
                "success": (status == "SUCCESS" or (not error and bool(raw_text))),
                "response": resp_text,
                "reply": resp_text,
                "conversation_id": self.conversation_id,
                "error": error,
                "duration": duration,
                "cot_leaked": cot_leaked,
            }

    def _close_internal(self):
        self.is_ready = False
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None

    def close(self):
        with self.lock:
            self._close_internal()


class AgyDriver:
    def __init__(self, cli_path: str = "agy", timeout: int = 90):
        self.cli_path = cli_path
        self.timeout = timeout
        self.mock_mode = False  # If True, generates simulated replies for test
        self.persistent_worker = AgyPersistentWorker(cli_path=cli_path, timeout=timeout)
        self.use_persistent = True

    def test_cli(self) -> Tuple[bool, str]:
        """Test if agy CLI is executable and check its status."""
        try:
            cmd = [self.cli_path, "--version"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, cwd=runtime_paths.get_data_dir())
            if res.returncode == 0:
                return True, f"AGY CLI 可用 (版本: {res.stdout.strip()})"
            return False, f"AGY CLI 返回错误代码 {res.returncode}: {res.stderr.strip()}"
        except FileNotFoundError:
            return False, f"未找到可执行文件 '{self.cli_path}'，请确认已加入系统 PATH 或配置绝对路径"
        except Exception as e:
            return False, f"执行 AGY CLI 异常: {str(e)}"

    def prewarm(
        self,
        conversation_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        skip_permissions: bool = True,
        extra_args: Optional[str] = None,
        logger: Optional[Callable[[str], None]] = None
    ):
        """Pre-warm a persistent background worker at bridge startup."""
        if not self.use_persistent or self.mock_mode:
            return

        def _warm():
            self.persistent_worker.start_worker(
                conv_id=conversation_id,
                model=model,
                effort=effort,
                skip_permissions=skip_permissions,
                extra_args=extra_args,
                logger=logger
            )

        t = threading.Thread(target=_warm, daemon=True)
        t.start()

    def execute_prompt(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        mode: Optional[str] = None,
        skip_permissions: bool = True,
        extra_args: Optional[str] = None,
        logger: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Execute a prompt using either warm persistent worker or fallback to single-shot subprocess.
        """
        if self.mock_mode:
            time.sleep(1.0)
            mock_text = f"【测试模式回复】已收到你的消息：“{prompt[:30]}”"
            return {
                "success": True,
                "response": mock_text,
                "reply": mock_text,
                "conversation_id": conversation_id or "mock_conv_12345",
                "error": "",
                "duration": 1.0,
            }

        # 1. Try persistent worker first for maximum speed
        if self.use_persistent and not mode:
            # Check if worker is ready and matches conversation
            w = self.persistent_worker
            need_start = False
            if not w.is_ready or not w.proc or w.proc.poll() is not None:
                need_start = True
            elif conversation_id and w.conversation_id and w.conversation_id != conversation_id:
                need_start = True
            elif not conversation_id and w.used_turns > 0:
                need_start = True

            if need_start:
                if logger:
                    logger(f"[AGY] 启动常驻交互进程 (conv={conversation_id or '新建'})...")
                ok = w.start_worker(
                    conv_id=conversation_id,
                    model=model,
                    effort=effort,
                    skip_permissions=skip_permissions,
                    extra_args=extra_args,
                    logger=logger
                )
                if not ok:
                    need_start = False

            if w.is_ready and w.proc and w.proc.poll() is None:
                if logger:
                    safe_preview = prompt.replace("\n", " ")[:60]
                    logger(f"[AGY 常驻] 发送调度: conv={w.conversation_id} | prompt='{safe_preview}...'")
                res = w.send_prompt(prompt, timeout=self.timeout, logger=logger)
                if res and res.get("success"):
                    return res
                if logger:
                    logger(f"[AGY 常驻] 调用未成功或异常 ({res.get('error') if res else '无返回'})，自动切换至独立进程兜底...")

        # 2. Fallback to standard single-shot subprocess
        return self._execute_subprocess(
            prompt=prompt,
            conversation_id=conversation_id,
            model=model,
            effort=effort,
            mode=mode,
            skip_permissions=skip_permissions,
            extra_args=extra_args,
            logger=logger
        )

    def _execute_subprocess(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        mode: Optional[str] = None,
        skip_permissions: bool = True,
        extra_args: Optional[str] = None,
        logger: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        start_time = time.time()
        cmd = [self.cli_path, "--output-format", "json", "--disable-slash-commands"]

        if skip_permissions:
            cmd.append("--dangerously-skip-permissions")

        if conversation_id:
            cmd.extend(["--conversation", conversation_id])

        if model:
            m_norm = model.strip()
            m_lower = m_norm.lower().replace("_", "-")
            if m_lower in ("gemini-flash-3.8", "gemini-flash-38", "gemini-flash-3"):
                m_norm = "gemini-3.8-flash"
            cmd.extend(["--model", m_norm])

        if effort and effort.lower() not in ("none", "default", "默认", "默认 (不指定)", ""):
            cmd.extend(["--effort", effort.lower()])

        if mode and mode.lower() not in ("auto", "none", "default", "默认", ""):
            cmd.extend(["--mode", mode])

        if extra_args:
            for part in extra_args.split():
                if part.strip():
                    cmd.append(part.strip())

        cmd.append(f"--print={prompt}")

        if logger:
            safe_preview = prompt.replace("\n", " ")[:60]
            logger(f"[AGY 独立进程] 启动调度: conv={conversation_id or '新建'} | prompt='{safe_preview}...'")

        try:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NO_WINDOW

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                cwd=runtime_paths.get_data_dir(),
                creationflags=creationflags,
            )

            duration = time.time() - start_time
            stdout = proc.stdout.strip()
            stderr = proc.stderr.strip()

            parsed_json = None
            if stdout:
                for line in stdout.splitlines():
                    line = line.strip()
                    if line.startswith("{") and line.endswith("}"):
                        try:
                            parsed_json = json.loads(line)
                            break
                        except Exception:
                            continue

                if parsed_json is None:
                    try:
                        parsed_json = json.loads(stdout)
                    except Exception:
                        pass

            if parsed_json and isinstance(parsed_json, dict):
                err = parsed_json.get("error", "")
                status = parsed_json.get("status", "")
                raw_resp = (parsed_json.get("response", "") or "").strip()
                resp_text = strip_leaked_thinking(raw_resp)
                conv_id = parsed_json.get("conversation_id", "") or conversation_id or ""

                if err or status == "ERROR":
                    return {
                        "success": False,
                        "response": resp_text,
                        "reply": resp_text,
                        "conversation_id": conv_id,
                        "error": err or f"AGY 状态异常: {status}",
                        "duration": duration,
                    }

                return {
                    "success": True,
                    "response": resp_text,
                    "reply": resp_text,
                    "conversation_id": conv_id,
                    "error": "",
                    "duration": duration,
                    "cot_leaked": (resp_text != raw_resp),
                }

            if proc.returncode == 0 and stdout:
                clean_stdout = strip_leaked_thinking(stdout)
                return {
                    "success": True,
                    "response": clean_stdout,
                    "reply": clean_stdout,
                    "conversation_id": conversation_id or "",
                    "error": "",
                    "duration": duration,
                }

            err_msg = stderr or stdout or f"进程退出码 {proc.returncode}"
            return {
                "success": False,
                "response": "",
                "reply": "",
                "conversation_id": conversation_id or "",
                "error": err_msg,
                "duration": duration,
            }

        except subprocess.TimeoutExpired:
            duration = time.time() - start_time
            return {
                "success": False,
                "response": "",
                "conversation_id": conversation_id or "",
                "error": f"调用超时 ({self.timeout}秒未响应)",
                "duration": duration,
            }
        except Exception as e:
            duration = time.time() - start_time
            return {
                "success": False,
                "response": "",
                "conversation_id": conversation_id or "",
                "error": f"调用异常: {str(e)}",
                "duration": duration,
            }

    def close(self):
        if self.persistent_worker:
            self.persistent_worker.close()

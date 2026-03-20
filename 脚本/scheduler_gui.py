#!/usr/bin/env python3
"""Desktop GUI for scheduler + recipients + run + reports."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from services import (
    ai_config_service,
    ai_service,
    config_service,
    lock_service,
    progress_service,
    report_service,
    run_service,
    targeted_progress_service,
)


SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent
CONFIG_FILE = BASE_DIR / "閰嶇疆鏂囦欢" / "schedule_config.json"
DEFAULT_TIME = "18:00"
IS_WINDOWS = os.name == "nt"


def get_background_python() -> str:
    exe = Path(sys.executable)
    if IS_WINDOWS:
        if exe.name.lower() == "pythonw.exe":
            return str(exe)
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def is_valid_time(value: str) -> bool:
    return bool(re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value))


def load_default_time() -> str:
    if not CONFIG_FILE.exists():
        return DEFAULT_TIME
    try:
        payload = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        candidate = str(payload.get("schedule_time", DEFAULT_TIME))
        return candidate if is_valid_time(candidate) else DEFAULT_TIME
    except Exception:
        return DEFAULT_TIME


def save_default_time(schedule_time: str) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        json.dumps({"schedule_time": schedule_time}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def launch_scheduler(schedule_time: str, run_now: bool) -> None:
    cmd = [get_background_python(), str(SCRIPT_DIR / "schedule_supervisor.py"), "--schedule-time", schedule_time]
    if run_now:
        cmd.append("--run-now")

    creationflags = 0
    if IS_WINDOWS:
        creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        creationflags |= getattr(subprocess, "DETACHED_PROCESS", 0)

    subprocess.Popen(cmd, cwd=str(BASE_DIR), creationflags=creationflags)


class SchedulerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("娓告垙淇℃伅璋冨害")
        self.root.geometry("860x620")
        self.root.resizable(True, True)

        self.status = tk.StringVar(value="Ready")
        self.run_status = tk.StringVar(value="Idle")
        self.run_progress_text = tk.StringVar(value="0%")
        self.targeted_status = tk.StringVar(value="精准采集空闲")
        self.targeted_progress_text = tk.StringVar(value="0%")
        self.report_status = tk.StringVar(value="鏆傛棤鎶ュ憡鏁版嵁")
        self._ranked_report_view: dict[str, Any] = {}
        self._current_report_items: list[dict[str, Any]] = []
        self._current_report_item: dict[str, Any] | None = None

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True, padx=8, pady=8)

        self.tab_schedule = ttk.Frame(notebook)
        self.tab_recipients = ttk.Frame(notebook)
        self.tab_run = ttk.Frame(notebook)
        self.tab_reports = ttk.Frame(notebook)
        self.tab_ai = ttk.Frame(notebook)

        notebook.add(self.tab_schedule, text="调度")
        notebook.add(self.tab_recipients, text="收件人")
        notebook.add(self.tab_run, text="执行")
        notebook.add(self.tab_reports, text="报告")
        notebook.add(self.tab_ai, text="AI设置")

        self._build_schedule_tab()
        self._build_recipients_tab()
        self._build_run_tab()
        self._build_reports_tab()
        self._build_ai_tab()

        self._recipients_mtime: float | None = None
        self._start_auto_refresh()
        self.refresh_recipients(force=True)
        self.refresh_runtime_progress()
        self.refresh_targeted_progress()
        self.refresh_reports()

    def _build_schedule_tab(self) -> None:
        frame = ttk.Frame(self.tab_schedule, padding=16)
        frame.pack(fill="both", expand=True)

        self.current_time = tk.StringVar(value=load_default_time())
        self.run_now = tk.BooleanVar(value=False)

        ttk.Label(frame, text="执行时间 (HH:MM)").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.current_time, width=12).grid(row=0, column=1, padx=(12, 0), sticky="w")

        ttk.Checkbutton(frame, text="启动后立刻执行一次", variable=self.run_now).grid(
            row=1, column=0, columnspan=2, pady=(12, 0), sticky="w"
        )

        button_row = ttk.Frame(frame)
        button_row.grid(row=2, column=0, columnspan=2, pady=(18, 0), sticky="w")
        ttk.Button(button_row, text="保存默认时间", command=self.on_save).pack(side="left")
        ttk.Button(button_row, text="启动定时任务", command=self.on_start).pack(side="left", padx=(10, 0))

        ttk.Label(frame, textvariable=self.status, foreground="#1e6aa8").grid(
            row=3, column=0, columnspan=2, pady=(18, 0), sticky="w"
        )
        ttk.Label(
            frame,
            text="提示：python schedule_supervisor.py --schedule-time HH:MM（需要立刻执行可加 --run-now）",
            wraplength=700,
            justify="left",
            foreground="#666666",
        ).grid(row=4, column=0, columnspan=2, pady=(12, 0), sticky="w")

    def _build_recipients_tab(self) -> None:
        frame = ttk.Frame(self.tab_recipients, padding=12)
        frame.pack(fill="both", expand=True)

        top = ttk.Frame(frame)
        top.pack(fill="x")

        ttk.Label(top, text="閭").pack(side="left")
        self.add_email = tk.StringVar()
        ttk.Entry(top, textvariable=self.add_email, width=32).pack(side="left", padx=(6, 12))

        ttk.Label(top, text="鍒嗙粍(閫楀彿)").pack(side="left")
        self.add_groups = tk.StringVar()
        ttk.Entry(top, textvariable=self.add_groups, width=24).pack(side="left", padx=(6, 12))

        ttk.Button(top, text="鏂板", command=self.on_add_recipient).pack(side="left")

        middle = ttk.Frame(frame)
        middle.pack(fill="both", expand=True, pady=(12, 0))

        columns = ("email", "enabled", "groups")
        self.recipients_tree = ttk.Treeview(middle, columns=columns, show="headings", selectmode="extended")
        self.recipients_tree.heading("email", text="閭")
        self.recipients_tree.heading("enabled", text="鍚敤")
        self.recipients_tree.heading("groups", text="鍒嗙粍")
        self.recipients_tree.column("email", width=320)
        self.recipients_tree.column("enabled", width=90, anchor="center")
        self.recipients_tree.column("groups", width=220)

        tree_scroll = ttk.Scrollbar(middle, orient="vertical", command=self.recipients_tree.yview)
        self.recipients_tree.configure(yscrollcommand=tree_scroll.set)
        self.recipients_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

        bottom = ttk.Frame(frame)
        bottom.pack(fill="x", pady=(12, 0))

        ttk.Button(bottom, text="批量导入", command=self.on_bulk_import).pack(side="left")
        ttk.Button(bottom, text="全选", command=self.on_select_all_recipients).pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="清空选择", command=self.on_clear_recipients_selection).pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="启用/禁用", command=self.on_toggle_recipient).pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="删除", command=self.on_delete_recipient).pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="刷新", command=self.refresh_recipients).pack(side="left", padx=(8, 0))

        ttk.Button(bottom, text="导入JSON", command=self.on_import_json).pack(side="right")
        ttk.Button(bottom, text="导入CSV", command=self.on_import_csv).pack(side="right", padx=(0, 8))
        ttk.Button(bottom, text="导出CSV", command=self.on_export_csv).pack(side="right", padx=(0, 8))
        ttk.Button(bottom, text="导出JSON", command=self.on_export_json).pack(side="right", padx=(0, 8))

    def _build_run_tab(self) -> None:
        frame = ttk.Frame(self.tab_run, padding=12)
        frame.pack(fill="both", expand=True)

        top = ttk.Frame(frame)
        top.pack(fill="x")

        ttk.Label(top, text="分组").pack(side="left")
        self.group_var = tk.StringVar(value="daily")
        self.group_combo = ttk.Combobox(top, textvariable=self.group_var, width=16, state="readonly")
        self.group_combo.pack(side="left", padx=(6, 12))

        ttk.Button(top, text="运行采集", command=self.on_run_spider).pack(side="left")
        ttk.Button(top, text="停止采集", command=self.on_stop_spider).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="干跑发送", command=self.on_dry_send).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="按组发送", command=self.on_send_group).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="清除运行锁", command=self.on_clear_lock).pack(side="left", padx=(8, 0))

        select_frame = ttk.Frame(frame)
        select_frame.pack(fill="both", expand=True, pady=(12, 0))
        ttk.Label(select_frame, text="选择测试发送收件人：").pack(anchor="w")

        self.test_listbox = tk.Listbox(select_frame, selectmode="extended", height=8)
        list_scroll = ttk.Scrollbar(select_frame, orient="vertical", command=self.test_listbox.yview)
        self.test_listbox.configure(yscrollcommand=list_scroll.set)
        self.test_listbox.pack(side="left", fill="both", expand=True)
        list_scroll.pack(side="right", fill="y")

        test_row = ttk.Frame(frame)
        test_row.pack(anchor="w", pady=(10, 0))
        ttk.Button(test_row, text="全选", command=self.on_select_all_tests).pack(side="left")
        ttk.Button(test_row, text="清空选择", command=self.on_clear_test_selection).pack(side="left", padx=(8, 0))
        ttk.Button(test_row, text="测试发送(选中)", command=self.on_test_send).pack(side="left", padx=(8, 0))

        status_row = ttk.Frame(frame)
        status_row.pack(fill="x", pady=(12, 0))
        ttk.Label(status_row, text="状态：").pack(side="left")
        ttk.Label(status_row, textvariable=self.run_status, foreground="#1e6aa8").pack(side="left", padx=(6, 0))
        self.run_progress_var = tk.IntVar(value=0)
        ttk.Progressbar(status_row, maximum=100, variable=self.run_progress_var, length=260).pack(
            side="left", padx=(12, 8)
        )
        ttk.Label(status_row, textvariable=self.run_progress_text, foreground="#444444").pack(side="left")

        targeted_frame = ttk.LabelFrame(frame, text="精准采集")
        targeted_frame.pack(fill="x", pady=(10, 0))
        self.targeted_start_var = tk.StringVar(value="")
        self.targeted_end_var = tk.StringVar(value="")
        self.targeted_query_var = tk.StringVar(value="")
        self.targeted_match_mode_var = tk.StringVar(value="exact")
        self.targeted_threshold_var = tk.StringVar(value="70")
        self.targeted_data_mode_var = tk.StringVar(value="history_only")
        self.targeted_provider_var = tk.StringVar(value="")
        self.targeted_temp_key_var = tk.StringVar(value="")

        row1 = ttk.Frame(targeted_frame)
        row1.pack(fill="x", pady=(6, 0))
        ttk.Label(row1, text="开始日期").pack(side="left")
        ttk.Entry(row1, textvariable=self.targeted_start_var, width=12).pack(side="left", padx=(6, 10))
        ttk.Label(row1, text="结束日期").pack(side="left")
        ttk.Entry(row1, textvariable=self.targeted_end_var, width=12).pack(side="left", padx=(6, 10))
        ttk.Label(row1, text="游戏关键词").pack(side="left")
        ttk.Entry(row1, textvariable=self.targeted_query_var, width=36).pack(side="left", padx=(6, 10))
        ttk.Label(row1, text="匹配").pack(side="left")
        ttk.Combobox(
            row1,
            textvariable=self.targeted_match_mode_var,
            values=["exact", "fuzzy"],
            width=8,
            state="readonly",
        ).pack(side="left", padx=(6, 10))
        ttk.Label(row1, text="阈值").pack(side="left")
        ttk.Entry(row1, textvariable=self.targeted_threshold_var, width=6).pack(side="left", padx=(6, 10))
        ttk.Label(row1, text="数据模式").pack(side="left")
        ttk.Combobox(
            row1,
            textvariable=self.targeted_data_mode_var,
            values=["history_only", "history_plus_realtime"],
            width=20,
            state="readonly",
        ).pack(side="left", padx=(6, 0))

        row2 = ttk.Frame(targeted_frame)
        row2.pack(fill="x", pady=(6, 0))
        ttk.Label(row2, text="平台多选(留空=全平台)：").pack(side="left")
        self.targeted_sites_listbox = tk.Listbox(row2, selectmode="extended", height=5, exportselection=False, width=42)
        self.targeted_sites_listbox.pack(side="left", padx=(6, 10))
        sites_scroll = ttk.Scrollbar(row2, orient="vertical", command=self.targeted_sites_listbox.yview)
        self.targeted_sites_listbox.configure(yscrollcommand=sites_scroll.set)
        sites_scroll.pack(side="left", fill="y")
        button_col = ttk.Frame(row2)
        button_col.pack(side="left", padx=(10, 0))
        ttk.Button(button_col, text="运行精准采集", command=self.on_run_targeted).pack(anchor="w")
        ttk.Button(button_col, text="停止精准采集", command=self.on_stop_targeted,).pack(anchor="w", pady=(6, 0))
        ttk.Button(button_col, text="发送精准结果", command=self.on_send_targeted).pack(anchor="w", pady=(6, 0))
        ttk.Button(button_col, text="图片识别游戏", command=self.on_identify_targeted_image).pack(anchor="w", pady=(6, 0))

        row3 = ttk.Frame(targeted_frame)
        row3.pack(fill="x", pady=(6, 0))
        ttk.Label(row3, text="识别Provider").pack(side="left")
        ttk.Entry(row3, textvariable=self.targeted_provider_var, width=20).pack(side="left", padx=(6, 10))
        ttk.Label(row3, text="临时API Key").pack(side="left")
        ttk.Entry(row3, textvariable=self.targeted_temp_key_var, width=36).pack(side="left", padx=(6, 10))

        row4 = ttk.Frame(targeted_frame)
        row4.pack(fill="x", pady=(6, 6))
        ttk.Label(row4, textvariable=self.targeted_status, foreground="#1e6aa8").pack(side="left")
        self.targeted_progress_var = tk.IntVar(value=0)
        ttk.Progressbar(row4, maximum=100, variable=self.targeted_progress_var, length=220).pack(side="left", padx=(10, 8))
        ttk.Label(row4, textvariable=self.targeted_progress_text, foreground="#444444").pack(side="left")

        output_frame = ttk.Frame(frame)
        output_frame.pack(fill="both", expand=True, pady=(8, 0))
        ttk.Label(output_frame, text="输出（最近一次）：").pack(anchor="w")
        self.output_text = tk.Text(output_frame, height=12, wrap="word")
        output_scroll = ttk.Scrollbar(output_frame, orient="vertical", command=self.output_text.yview)
        self.output_text.configure(yscrollcommand=output_scroll.set)
        self.output_text.pack(side="left", fill="both", expand=True)
        output_scroll.pack(side="right", fill="y")

    def _build_reports_tab(self) -> None:
        frame = ttk.Frame(self.tab_reports, padding=12)
        frame.pack(fill="both", expand=True)

        top = ttk.Frame(frame)
        top.pack(fill="x")
        ttk.Button(top, text="刷新报告", command=self.refresh_reports).pack(side="left")
        ttk.Label(top, textvariable=self.report_status, foreground="#1e6aa8").pack(side="left", padx=(10, 0))

        self.reports_text = tk.Text(frame, height=4, wrap="word")
        self.reports_text.pack(fill="x", pady=(10, 8))

        body = ttk.Panedwindow(frame, orient="horizontal")
        body.pack(fill="both", expand=True)

        tag_frame = ttk.Frame(body)
        body.add(tag_frame, weight=1)
        ttk.Label(tag_frame, text="标签").pack(anchor="w")
        self.report_tags_listbox = tk.Listbox(tag_frame, exportselection=False)
        tag_scroll = ttk.Scrollbar(tag_frame, orient="vertical", command=self.report_tags_listbox.yview)
        self.report_tags_listbox.configure(yscrollcommand=tag_scroll.set)
        self.report_tags_listbox.pack(side="left", fill="both", expand=True, pady=(6, 0))
        tag_scroll.pack(side="right", fill="y", pady=(6, 0))
        self.report_tags_listbox.bind("<<ListboxSelect>>", self.on_report_tag_select)

        title_frame = ttk.Frame(body)
        body.add(title_frame, weight=3)
        ttk.Label(title_frame, text="标题列表（已隐性置顶）").pack(anchor="w")
        self.report_titles_tree = ttk.Treeview(
            title_frame,
            columns=("date", "title", "pinned"),
            show="headings",
            selectmode="browse",
        )
        self.report_titles_tree.heading("date", text="日期")
        self.report_titles_tree.heading("title", text="标题")
        self.report_titles_tree.heading("pinned", text="置顶")
        self.report_titles_tree.column("date", width=100, anchor="center")
        self.report_titles_tree.column("title", width=540, anchor="w")
        self.report_titles_tree.column("pinned", width=80, anchor="center")
        title_scroll = ttk.Scrollbar(title_frame, orient="vertical", command=self.report_titles_tree.yview)
        self.report_titles_tree.configure(yscrollcommand=title_scroll.set)
        self.report_titles_tree.pack(side="left", fill="both", expand=True, pady=(6, 0))
        title_scroll.pack(side="right", fill="y", pady=(6, 0))
        self.report_titles_tree.bind("<<TreeviewSelect>>", self.on_report_item_select)

        detail_frame = ttk.LabelFrame(frame, text="详情")
        detail_frame.pack(fill="both", expand=True, pady=(10, 0))
        self.report_detail_text = tk.Text(detail_frame, height=8, wrap="word")
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=self.report_detail_text.yview)
        self.report_detail_text.configure(yscrollcommand=detail_scroll.set)
        self.report_detail_text.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        detail_scroll.pack(side="right", fill="y", pady=4, padx=(0, 4))

        action_row = ttk.Frame(frame)
        action_row.pack(fill="x", pady=(8, 0))
        self.open_link_btn = ttk.Button(action_row, text="打开原文", command=self.on_open_report_link, state="disabled")
        self.open_link_btn.pack(side="left")

    def _build_ai_tab(self) -> None:
        frame = ttk.Frame(self.tab_ai, padding=12)
        frame.pack(fill="both", expand=True)

        self.ai_enabled_var = tk.BooleanVar(value=False)
        self.ai_provider_var = tk.StringVar(value="openai_compatible")
        self.ai_prompt_var = tk.StringVar(value="insight_v1")
        self.ai_model_var = tk.StringVar(value="")
        self.ai_base_url_var = tk.StringVar(value="")
        self.ai_api_env_var = tk.StringVar(value="OPENAI_API_KEY")
        self.ai_timeout_var = tk.StringVar(value="30")
        self.ai_retry_var = tk.StringVar(value="2")
        self.ai_max_items_var = tk.StringVar(value="25")
        self.ai_max_chars_var = tk.StringVar(value="1200")
        self.ai_temperature_var = tk.StringVar(value="0.2")
        self.ai_temp_key_var = tk.StringVar(value="")
        self.ai_status_var = tk.StringVar(value="AI配置未加载")

        row1 = ttk.Frame(frame)
        row1.pack(fill="x")
        ttk.Checkbutton(row1, text="启用AI解读", variable=self.ai_enabled_var).pack(side="left")
        ttk.Label(row1, text="Provider").pack(side="left", padx=(16, 6))
        ttk.Entry(row1, textvariable=self.ai_provider_var, width=20).pack(side="left")
        ttk.Label(row1, text="Prompt").pack(side="left", padx=(12, 6))
        ttk.Entry(row1, textvariable=self.ai_prompt_var, width=16).pack(side="left")

        row2 = ttk.Frame(frame)
        row2.pack(fill="x", pady=(10, 0))
        ttk.Label(row2, text="Model").pack(side="left")
        ttk.Entry(row2, textvariable=self.ai_model_var, width=20).pack(side="left", padx=(6, 12))
        ttk.Label(row2, text="Base URL").pack(side="left")
        ttk.Entry(row2, textvariable=self.ai_base_url_var, width=44).pack(side="left", padx=(6, 0))

        row3 = ttk.Frame(frame)
        row3.pack(fill="x", pady=(10, 0))
        ttk.Label(row3, text="API变量").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_api_env_var, width=20).pack(side="left", padx=(6, 12))
        ttk.Label(row3, text="Timeout").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_timeout_var, width=6).pack(side="left", padx=(6, 12))
        ttk.Label(row3, text="Retry").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_retry_var, width=6).pack(side="left", padx=(6, 12))
        ttk.Label(row3, text="MaxItems").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_max_items_var, width=6).pack(side="left", padx=(6, 12))
        ttk.Label(row3, text="MaxChars").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_max_chars_var, width=8).pack(side="left", padx=(6, 12))
        ttk.Label(row3, text="Temp").pack(side="left")
        ttk.Entry(row3, textvariable=self.ai_temperature_var, width=6).pack(side="left", padx=(6, 0))

        row4 = ttk.Frame(frame)
        row4.pack(fill="x", pady=(10, 0))
        ttk.Label(row4, text="临时API Key").pack(side="left")
        ttk.Entry(row4, textvariable=self.ai_temp_key_var, width=44).pack(side="left", padx=(6, 12))
        ttk.Button(row4, text="测试连接", command=self.on_ai_test).pack(side="left")
        ttk.Button(row4, text="运行AI解读", command=self.on_ai_run).pack(side="left", padx=(8, 0))
        ttk.Button(row4, text="保存AI配置", command=self.on_ai_save).pack(side="left", padx=(8, 0))
        ttk.Button(row4, text="刷新配置", command=self.load_ai_config_to_form).pack(side="left", padx=(8, 0))

        ttk.Label(frame, textvariable=self.ai_status_var, foreground="#1e6aa8").pack(anchor="w", pady=(10, 0))

        output_frame = ttk.Frame(frame)
        output_frame.pack(fill="both", expand=True, pady=(8, 0))
        ttk.Label(output_frame, text="输出：").pack(anchor="w")
        self.ai_output_text = tk.Text(output_frame, height=10, wrap="word")
        ai_scroll = ttk.Scrollbar(output_frame, orient="vertical", command=self.ai_output_text.yview)
        self.ai_output_text.configure(yscrollcommand=ai_scroll.set)
        self.ai_output_text.pack(side="left", fill="both", expand=True)
        ai_scroll.pack(side="right", fill="y")

        self.load_ai_config_to_form()

    def load_ai_config_to_form(self) -> None:
        cfg = ai_config_service.load_config()
        provider_name, provider_cfg = ai_config_service.get_provider(cfg, None)
        provider_cfg = provider_cfg or {}
        self.ai_enabled_var.set(bool(cfg.get("enabled", False)))
        self.ai_provider_var.set(provider_name or "openai_compatible")
        self.ai_prompt_var.set(str(cfg.get("prompt_template", "insight_v1")))
        self.ai_model_var.set(str(provider_cfg.get("model", "")))
        self.ai_base_url_var.set(str(provider_cfg.get("base_url", "")))
        self.ai_api_env_var.set(str(provider_cfg.get("api_key_env", "OPENAI_API_KEY")))
        self.ai_timeout_var.set(str(provider_cfg.get("timeout_seconds", 30)))
        self.ai_retry_var.set(str(provider_cfg.get("retry_times", 2)))
        self.ai_max_items_var.set(str(provider_cfg.get("max_items", 25)))
        self.ai_max_chars_var.set(str(provider_cfg.get("max_chars_per_item", 1200)))
        self.ai_temperature_var.set(str(provider_cfg.get("temperature", 0.2)))
        self.ai_status_var.set("AI配置已加载")

    def on_ai_save(self) -> None:
        cfg = ai_config_service.load_config()
        provider_name = self.ai_provider_var.get().strip() or "openai_compatible"
        providers = cfg.get("providers", {})
        if not isinstance(providers, dict):
            providers = {}
        provider_cfg = providers.get(provider_name, {})
        if not isinstance(provider_cfg, dict):
            provider_cfg = {}
        provider_cfg["enabled"] = True
        provider_cfg["base_url"] = self.ai_base_url_var.get().strip()
        provider_cfg["model"] = self.ai_model_var.get().strip()
        provider_cfg["api_key_env"] = self.ai_api_env_var.get().strip()
        provider_cfg["timeout_seconds"] = max(5, self._parse_int(self.ai_timeout_var.get(), 30))
        provider_cfg["retry_times"] = max(0, self._parse_int(self.ai_retry_var.get(), 2))
        provider_cfg["max_items"] = max(1, self._parse_int(self.ai_max_items_var.get(), 25))
        provider_cfg["max_chars_per_item"] = max(200, self._parse_int(self.ai_max_chars_var.get(), 1200))
        provider_cfg["temperature"] = self._parse_float(self.ai_temperature_var.get(), 0.2)
        providers[provider_name] = provider_cfg
        cfg["enabled"] = bool(self.ai_enabled_var.get())
        cfg["default_provider"] = provider_name
        cfg["prompt_template"] = self.ai_prompt_var.get().strip() or "insight_v1"
        cfg["providers"] = providers
        ai_config_service.save_config(cfg)
        self.ai_status_var.set("AI配置已保存")

    def on_ai_test(self) -> None:
        self.ai_status_var.set("正在测试连接...")
        self.ai_output_text.delete("1.0", "end")

        def worker() -> None:
            ok, reason, detail = ai_service.test_provider_connectivity(
                provider_name=self.ai_provider_var.get().strip() or None,
                override_key=self.ai_temp_key_var.get().strip() or None,
            )
            text = json.dumps(detail, ensure_ascii=False, indent=2)
            status = "AI连接测试成功" if ok else f"AI连接测试失败: {reason}"
            self.root.after(0, lambda: self._on_ai_test_finished(status, text))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ai_test_finished(self, status: str, output: str) -> None:
        self.ai_status_var.set(status)
        self.ai_output_text.delete("1.0", "end")
        self.ai_output_text.insert("end", output)

    def on_ai_run(self) -> None:
        provider = self.ai_provider_var.get().strip() or "openai_compatible"
        self._run_async("AI解读", lambda: run_service.run_ai_enrich(provider))

    def on_save(self) -> None:
        value = self.current_time.get().strip()
        if not is_valid_time(value):
            messagebox.showerror("Invalid time", "Please input time as HH:MM (24-hour), e.g. 09:30")
            return
        save_default_time(value)
        self.status.set(f"宸蹭繚瀛橀粯璁ゆ椂闂达細{value}")

    def on_start(self) -> None:
        value = self.current_time.get().strip()
        if not is_valid_time(value):
            messagebox.showerror("Invalid time", "Please input time as HH:MM (24-hour), e.g. 09:30")
            return
        try:
            launch_scheduler(value, run_now=self.run_now.get())
        except Exception as exc:  # pragma: no cover
            messagebox.showerror("Start failed", f"Could not start scheduler:\n{exc}")
            return
        self.status.set(f"定时任务已启动：{value}")
        messagebox.showinfo(
            "已启动",
            f"后台已启动定时任务。\n时间：{value}\n立刻执行：{'是' if self.run_now.get() else '否'}",
        )

    def refresh_recipients(self, force: bool = False) -> None:
        if not force and not self._has_recipients_changed():
            return
        payload = config_service.load_config()
        recipients = config_service.list_recipients(payload)
        groups = config_service.list_groups(payload)

        for item in self.recipients_tree.get_children():
            self.recipients_tree.delete(item)
        for entry in recipients:
            email = entry.get("email", "")
            enabled = "yes" if entry.get("enabled", True) else "no"
            group_text = ",".join(entry.get("groups", []))
            self.recipients_tree.insert("", "end", values=(email, enabled, group_text))

        self.group_combo["values"] = groups or ["daily"]
        if self.group_var.get() not in (groups or []):
            self.group_var.set((groups or ["daily"])[0])

        self.test_listbox.delete(0, tk.END)
        for entry in recipients:
            self.test_listbox.insert(tk.END, entry.get("email", ""))

        if hasattr(self, "targeted_sites_listbox"):
            selected_names = {self.targeted_sites_listbox.get(i) for i in self.targeted_sites_listbox.curselection()}
            self.targeted_sites_listbox.delete(0, tk.END)
            for name in run_service.list_enabled_site_names():
                self.targeted_sites_listbox.insert(tk.END, name)
            if selected_names:
                for idx in range(self.targeted_sites_listbox.size()):
                    if self.targeted_sites_listbox.get(idx) in selected_names:
                        self.targeted_sites_listbox.selection_set(idx)

    def _has_recipients_changed(self) -> bool:
        config_path = config_service.config_path()
        try:
            mtime = config_path.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if self._recipients_mtime != mtime:
            self._recipients_mtime = mtime
            return True
        return False

    def refresh_runtime_progress(self) -> None:
        lock_info = lock_service.current_lock() or {}
        progress = progress_service.load_progress() or {}

        lock_running = bool(lock_info) and bool(lock_info.get("_pid_alive", True)) and not bool(lock_info.get("_stale", False))
        running = lock_running or bool(progress.get("running", False))
        try:
            percent = int(progress.get("percent", 0))
        except Exception:
            percent = 0
        percent = max(0, min(100, percent))

        processed = progress.get("processed_candidates")
        total = progress.get("total_candidates")
        phase = str(progress.get("phase", "") or "")
        group = str(progress.get("group", "") or (lock_info.get("group", "") if lock_info else "") or "")

        if running:
            if isinstance(processed, int) and isinstance(total, int) and total > 0:
                status_text = f"运行中：{phase or 'spider'} {percent}% ({processed}/{total})"
            else:
                status_text = f"运行中：{phase or 'spider'} {percent}%"
            if group:
                status_text = f"{status_text} ｜ {group}"
            self.run_status.set(status_text)
            self.run_progress_var.set(percent)
            self.run_progress_text.set(f"{percent}%")
            return

        if progress.get("phase") == "done":
            self.run_status.set("最近一次采集已完成")
            self.run_progress_var.set(100)
            self.run_progress_text.set("100%")
            return

        if progress.get("phase") == "stopped":
            self.run_status.set("当前空闲（上次任务已停止）")
        elif progress.get("phase") == "failed":
            self.run_status.set("当前空闲（上次任务失败）")
        else:
            self.run_status.set("当前空闲")
        self.run_progress_var.set(0)
        self.run_progress_text.set("0%")

    def refresh_targeted_progress(self) -> None:
        lock_info = lock_service.current_lock() or {}
        progress = targeted_progress_service.load_progress() or {}
        lock_running = (
            bool(lock_info)
            and lock_info.get("action") == "targeted_spider"
            and bool(lock_info.get("_pid_alive", True))
            and not bool(lock_info.get("_stale", False))
        )
        running = lock_running or bool(progress.get("running", False))
        try:
            percent = int(progress.get("percent", 0))
        except Exception:
            percent = 0
        percent = max(0, min(100, percent))
        phase = str(progress.get("phase", "") or "")
        message = str(progress.get("message", "") or "")
        if running:
            text = f"精准采集中：{phase or 'running'} {percent}%"
            if message:
                text = f"{text} ｜ {message}"
            self.targeted_status.set(text)
            self.targeted_progress_var.set(percent)
            self.targeted_progress_text.set(f"{percent}%")
            return

        if phase == "done":
            self.targeted_status.set("精准采集已完成")
            self.targeted_progress_var.set(100)
            self.targeted_progress_text.set("100%")
            return
        if phase == "stopped":
            self.targeted_status.set("精准采集已停止")
        elif phase == "failed":
            self.targeted_status.set("精准采集失败")
        else:
            self.targeted_status.set("精准采集空闲")
        self.targeted_progress_var.set(0)
        self.targeted_progress_text.set("0%")

    def _start_auto_refresh(self) -> None:
        def tick() -> None:
            self.refresh_recipients()
            self.refresh_runtime_progress()
            self.refresh_targeted_progress()
            self.root.after(3000, tick)

        self.root.after(3000, tick)

    def on_add_recipient(self) -> None:
        email = self.add_email.get().strip()
        groups = self.add_groups.get().strip()
        group_list = [g.strip() for g in groups.split(",") if g.strip()] if groups else None
        result = config_service.add_recipient(email=email, groups=group_list)
        if not result.ok:
            messagebox.showwarning("鏂板澶辫触", result.message)
            return
        self.add_email.set("")
        self.add_groups.set("")
        self.refresh_recipients()
        messagebox.showinfo("鏂板鎴愬姛", f"宸叉柊澧烇細{email}")

    def on_bulk_import(self) -> None:
        popup = tk.Toplevel(self.root)
        popup.title("批量导入")
        popup.geometry("560x360")

        ttk.Label(popup, text="每行一个邮箱，可在邮箱后追加分组。").pack(anchor="w", padx=12, pady=(12, 0))
        text_box = tk.Text(popup, height=12, wrap="word")
        text_box.pack(fill="both", expand=True, padx=12, pady=12)

        def do_import() -> None:
            content = text_box.get("1.0", "end").strip()
            result = config_service.bulk_add(content)
            self.refresh_recipients()
            messagebox.showinfo(
                "批量导入",
                f"新增：{result.data.get('added', 0)}\n重复：{result.data.get('duplicate', 0)}\n无效：{result.data.get('invalid', 0)}",
            )
            popup.destroy()

        ttk.Button(popup, text="导入", command=do_import).pack(pady=(0, 12))

    def _get_selected_emails(self) -> list[str]:
        items = self.recipients_tree.selection()
        emails: list[str] = []
        for item in items:
            values = self.recipients_tree.item(item, "values")
            if values:
                emails.append(values[0])
        return emails

    def on_toggle_recipient(self) -> None:
        emails = self._get_selected_emails()
        if not emails:
            messagebox.showwarning("启用/禁用", "请至少选择一个收件人。")
            return
        for email in emails:
            current_enabled = True
            for entry in config_service.list_recipients():
                if str(entry.get("email", "")).strip().lower() == email.strip().lower():
                    current_enabled = bool(entry.get("enabled", True))
                    break
            config_service.set_enabled(email, not current_enabled)
        self.refresh_recipients()

    def on_delete_recipient(self) -> None:
        emails = self._get_selected_emails()
        if not emails:
            messagebox.showwarning("删除", "请至少选择一个收件人。")
            return
        if not messagebox.askyesno("纭", f"纭畾鍒犻櫎 {len(emails)} 涓敹浠朵汉鍚楋紵"):
            return
        for email in emails:
            config_service.delete_recipient(email)
        self.refresh_recipients()

    def on_select_all_recipients(self) -> None:
        items = self.recipients_tree.get_children()
        if items:
            self.recipients_tree.selection_set(items)

    def on_clear_recipients_selection(self) -> None:
        self.recipients_tree.selection_remove(self.recipients_tree.selection())

    def on_import_json(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
        if not path:
            return
        result = config_service.import_json(Path(path))
        if not result.ok:
            messagebox.showerror("瀵煎叆JSON", result.message)
            return
        self.refresh_recipients()
        messagebox.showinfo("导入JSON", "JSON 导入成功。")

    def on_import_csv(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        result = config_service.import_csv(Path(path))
        if not result.ok:
            messagebox.showerror("瀵煎叆CSV", result.message)
            return
        self.refresh_recipients()
        messagebox.showinfo("导入CSV", "CSV 导入成功。")

    def on_export_json(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON files", "*.json")])
        if not path:
            return
        result = config_service.export_json(Path(path))
        messagebox.showinfo("导出JSON", f"已导出到：{result.data.get('path')}")

    def on_export_csv(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        result = config_service.export_csv(Path(path))
        messagebox.showinfo("导出CSV", f"已导出到：{result.data.get('path')}")

    def on_run_spider(self) -> None:
        group = self.group_var.get().strip() or "daily"
        self._run_async("采集", lambda: run_service.run_spider(group))

    def on_dry_send(self) -> None:
        group = self.group_var.get().strip() or "daily"
        self._run_async("干跑发送", lambda: run_service.run_dry_send(group))

    def on_send_group(self) -> None:
        group = self.group_var.get().strip() or "daily"
        self._run_async("按组发送", lambda: run_service.run_send(group))

    def on_stop_spider(self) -> None:
        self._run_async("停止采集", run_service.stop_spider)

    def _selected_targeted_sites(self) -> list[str]:
        if not hasattr(self, "targeted_sites_listbox"):
            return []
        idxs = self.targeted_sites_listbox.curselection()
        return [self.targeted_sites_listbox.get(i) for i in idxs]

    def on_run_targeted(self) -> None:
        start_date = self.targeted_start_var.get().strip()
        end_date = self.targeted_end_var.get().strip()
        game_query = self.targeted_query_var.get().strip()
        match_mode = self.targeted_match_mode_var.get().strip() or "exact"
        fuzzy_threshold = self._parse_int(self.targeted_threshold_var.get(), 70)
        data_mode = self.targeted_data_mode_var.get().strip() or "history_only"
        selected_sites = self._selected_targeted_sites()
        self._run_async(
            "精准采集",
            lambda: run_service.run_targeted_query(
                start_date=start_date,
                end_date=end_date,
                platforms=selected_sites,
                game_query=game_query,
                match_mode=match_mode,
                fuzzy_threshold=fuzzy_threshold,
                data_mode=data_mode,
                sites=selected_sites,
            ),
        )

    def on_stop_targeted(self) -> None:
        self._run_async("停止精准采集", run_service.stop_targeted_query)

    def on_send_targeted(self) -> None:
        group = self.group_var.get().strip() or "daily"
        selected_indices = self.test_listbox.curselection()
        selected = [self.test_listbox.get(i) for i in selected_indices]
        self._run_async("发送精准结果", lambda: run_service.run_targeted_send(group=group, selected_emails=selected))

    def on_identify_targeted_image(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Image files", "*.png;*.jpg;*.jpeg;*.webp;*.bmp")])
        if not path:
            return
        provider = self.targeted_provider_var.get().strip()
        temp_key = self.targeted_temp_key_var.get().strip()
        self._run_async(
            "图片识别",
            lambda: run_service.run_targeted_identify_image(path, provider_name=provider or None, temp_api_key=temp_key or None),
        )

    def on_test_send(self) -> None:
        selected_indices = self.test_listbox.curselection()
        selected = [self.test_listbox.get(i) for i in selected_indices]
        if not selected:
            messagebox.showwarning("测试发送", "请在列表中选择收件人。")
            return
        self._run_async("测试发送", lambda: run_service.run_test_send(selected))

    def on_clear_lock(self) -> None:
        cleared = lock_service.force_clear_lock()
        if cleared:
            self.run_status.set("运行锁已清除")
            messagebox.showinfo("清除运行锁", "已清除运行锁，可重新发起采集。")
        else:
            messagebox.showinfo("清除运行锁", "当前没有运行锁。")

    def on_select_all_tests(self) -> None:
        if self.test_listbox.size() > 0:
            self.test_listbox.selection_set(0, tk.END)

    def on_clear_test_selection(self) -> None:
        self.test_listbox.selection_clear(0, tk.END)

    def _run_async(self, label: str, func) -> None:
        self.run_status.set(f"杩愯涓細{label}...")
        self._set_run_buttons_state("disabled")

        def worker() -> None:
            result = func()
            self.root.after(0, lambda: self._on_run_finished(label, result))

        threading.Thread(target=worker, daemon=True).start()

    def _on_run_finished(self, label: str, result: run_service.RunResult) -> None:
        self._set_run_buttons_state("normal")
        if label == "采集" and result.code == "started":
            group = str((result.data or {}).get("group", "") or "").strip()
            suffix = f"（{group}）" if group else ""
            self.run_status.set(f"采集任务已启动{suffix}")
        elif label == "采集" and result.code == "already_running":
            self.run_status.set("采集任务已在运行")
        elif label == "停止采集" and result.ok:
            self.run_status.set("采集任务已停止")
        elif label == "精准采集" and result.code == "started":
            self.targeted_status.set("精准采集任务已启动")
        elif label == "精准采集" and result.code == "already_running":
            self.targeted_status.set("精准采集任务已在运行")
        elif label == "停止精准采集" and result.ok:
            self.targeted_status.set("精准采集任务已停止")
        elif label == "发送精准结果" and result.ok:
            self.targeted_status.set("精准结果发送完成")
        elif label == "图片识别" and result.ok:
            parsed = (result.data or {}).get("result", {})
            if isinstance(parsed, dict):
                best_guess = str(parsed.get("best_guess", "") or "").strip()
                if best_guess:
                    self.targeted_query_var.set(best_guess)
                    self.targeted_status.set(f"图片识别完成，已回填：{best_guess}")
                else:
                    self.targeted_status.set("图片识别完成")
            else:
                self.targeted_status.set("图片识别完成")
        else:
            self.run_status.set(f"{label} 已完成：{'成功' if result.ok else '失败'}")
        self.output_text.delete("1.0", "end")
        if result.data:
            output = result.data.get("stdout") or ""
            error = result.data.get("stderr") or ""
            combined = output
            if error:
                combined = f"{output}\n\n[stderr]\n{error}"
            if result.data.get("log_path"):
                combined = (combined + "\n\n" if combined else "") + f"log: {result.data.get('log_path')}"
            sites = result.data.get("sites")
            if isinstance(sites, list) and sites:
                combined = (combined + "\n\n" if combined else "") + f"sites({len(sites)}): {', '.join(str(x) for x in sites)}"
            self.output_text.insert("end", combined)
        if not result.ok:
            messagebox.showwarning("鎵ц澶辫触", result.message)
        self.refresh_runtime_progress()
        self.refresh_targeted_progress()
        self.refresh_reports()

    def _set_run_buttons_state(self, state: str) -> None:
        def walk(widget: tk.Widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button):
                    child.configure(state=state)
                walk(child)

        walk(self.tab_run)

    def _parse_int(self, raw: str, fallback: int) -> int:
        try:
            return int(str(raw).strip())
        except Exception:
            return fallback

    def _parse_float(self, raw: str, fallback: float) -> float:
        try:
            return float(str(raw).strip())
        except Exception:
            return fallback

    def refresh_reports(self) -> None:
        crawl = report_service.latest_report("crawl_report")
        send = report_service.latest_report("send_report")
        garble = report_service.latest_report("garble_report")
        lines = [
            report_service.summarize_report(crawl, "crawl_report"),
            report_service.summarize_report(send, "send_report"),
            report_service.summarize_report(garble, "garble_report"),
        ]
        self.reports_text.delete("1.0", "end")
        self.reports_text.insert("end", "\n".join(lines))

        self._ranked_report_view = report_service.build_ranked_report_view()
        tags = self._ranked_report_view.get("tags", [])
        items_total = int(self._ranked_report_view.get("total_items", 0))
        self.report_status.set(f"标签 {len(tags)} ｜ 条目 {items_total}")
        self._render_report_tags()

    def _render_report_tags(self) -> None:
        self.report_tags_listbox.delete(0, tk.END)
        for item in self.report_titles_tree.get_children():
            self.report_titles_tree.delete(item)
        self.report_detail_text.delete("1.0", "end")
        self._current_report_items = []
        self._current_report_item = None
        self.open_link_btn.configure(state="disabled")

        tags = self._ranked_report_view.get("tags", [])
        if not isinstance(tags, list) or not tags:
            self.report_tags_listbox.insert(tk.END, "暂无标签")
            return
        for tag in tags:
            name = str(tag.get("name", "")).strip()
            count = int(tag.get("count", 0))
            self.report_tags_listbox.insert(tk.END, f"{name} ({count})")
        self.report_tags_listbox.selection_set(0)
        self.on_report_tag_select(None)

    def on_report_tag_select(self, _event) -> None:
        idxs = self.report_tags_listbox.curselection()
        if not idxs:
            return
        tags = self._ranked_report_view.get("tags", [])
        if not isinstance(tags, list) or idxs[0] >= len(tags):
            return
        tag_name = str(tags[idxs[0]].get("name", "")).strip()
        items_by_tag = self._ranked_report_view.get("items_by_tag", {})
        rows = items_by_tag.get(tag_name, []) if isinstance(items_by_tag, dict) else []
        if not isinstance(rows, list):
            rows = []
        self._current_report_items = rows

        for item in self.report_titles_tree.get_children():
            self.report_titles_tree.delete(item)
        for i, row in enumerate(rows):
            self.report_titles_tree.insert(
                "",
                "end",
                iid=f"report_row_{i}",
                values=(
                    str(row.get("source_date", "") or "-"),
                    str(row.get("title", "") or ""),
                    "是" if bool(row.get("pinned", False)) else "",
                ),
            )
        self.report_detail_text.delete("1.0", "end")
        self._current_report_item = None
        self.open_link_btn.configure(state="disabled")
        if rows:
            self.report_titles_tree.selection_set("report_row_0")
            self.on_report_item_select(None)

    def on_report_item_select(self, _event) -> None:
        selected = self.report_titles_tree.selection()
        if not selected:
            return
        iid = selected[0]
        if not iid.startswith("report_row_"):
            return
        try:
            index = int(iid.replace("report_row_", ""))
        except Exception:
            return
        if index < 0 or index >= len(self._current_report_items):
            return
        row = self._current_report_items[index]
        self._current_report_item = row
        self.report_detail_text.delete("1.0", "end")
        detail = (
            f"标题：{row.get('title', '')}\n"
            f"日期：{row.get('source_date', '-')}\n"
            f"来源：{row.get('platform', '-')}\n"
            f"类型：{row.get('content_type', '-')}\n"
            f"置顶：{'是' if bool(row.get('pinned', False)) else '否'}\n\n"
            f"摘要：\n{row.get('summary', '')}\n\n"
            f"原文：{row.get('url', '')}"
        )
        self.report_detail_text.insert("end", detail)
        self.open_link_btn.configure(state="normal" if str(row.get("url", "")).strip() else "disabled")

    def on_open_report_link(self) -> None:
        if not self._current_report_item:
            return
        url = str(self._current_report_item.get("url", "")).strip()
        if not url:
            return
        try:
            webbrowser.open(url)
        except Exception as exc:
            messagebox.showwarning("打开链接失败", str(exc))


def main() -> None:
    root = tk.Tk()
    SchedulerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()


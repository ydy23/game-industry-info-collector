#!/usr/bin/env python3
"""Local web admin (Flask) for recipients + run + reports + AI settings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import Flask, make_response, redirect, render_template, request, session, url_for
from json_to_html import _sanitize_display_text

from services import (
    ai_config_service,
    ai_progress_service,
    ai_service,
    config_service,
    lock_service,
    progress_service,
    report_service,
    run_service,
    targeted_progress_service,
)

SCRIPT_DIR = Path(__file__).resolve().parent

app = Flask(
    __name__,
    template_folder=str(SCRIPT_DIR / "templates"),
    static_folder=str(SCRIPT_DIR / "static"),
)
app.secret_key = "game-info-local-admin"


def _message_from_request() -> str:
    return request.args.get("msg", "").strip()


def _render_json(payload: Any, filename: str) -> Any:
    data = json.dumps(_sanitize_for_display(payload), ensure_ascii=False, indent=2)
    response = make_response(data)
    response.headers["Content-Type"] = "application/json; charset=utf-8"
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return response


def _lock_for_ui() -> dict[str, Any] | None:
    lock_info = lock_service.current_lock()
    if not lock_info:
        return None
    if not bool(lock_info.get("_pid_alive", True)):
        lock_service.force_clear_lock()
        return None
    return lock_info


@app.route("/")
def index() -> str:
    reports = report_service.report_bundle()
    lock_info = _lock_for_ui()
    summary = [
        report_service.summarize_report(reports.get("crawl"), "crawl_report"),
        report_service.summarize_report(reports.get("send"), "send_report"),
        report_service.summarize_report(reports.get("garble"), "garble_report"),
        _summarize_ai(report_service.latest_report("ai_report")),
    ]
    return render_template("index.html", summary=summary, lock_info=lock_info)


@app.route("/recipients", methods=["GET", "POST"])
def recipients() -> str:
    msg = ""
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "add":
            email = request.form.get("email", "")
            groups = request.form.get("groups", "")
            group_list = [g.strip() for g in groups.split(",") if g.strip()] if groups else None
            result = config_service.add_recipient(email, group_list)
            msg = result.message
        elif action == "bulk":
            content = request.form.get("bulk_text", "")
            result = config_service.bulk_add(content)
            msg = (
                f"新增 {result.data.get('added', 0)}，"
                f"重复 {result.data.get('duplicate', 0)}，"
                f"无效 {result.data.get('invalid', 0)}"
            )
        elif action == "enable":
            for email in request.form.getlist("selected"):
                config_service.set_enabled(email, True)
            msg = "已启用选中的收件人。"
        elif action == "disable":
            for email in request.form.getlist("selected"):
                config_service.set_enabled(email, False)
            msg = "已禁用选中的收件人。"
        elif action == "delete":
            for email in request.form.getlist("selected"):
                config_service.delete_recipient(email)
            msg = "已删除选中的收件人。"
        elif action == "import_json":
            upload = request.files.get("upload")
            if upload and upload.filename:
                temp = _save_upload(upload)
                result = config_service.import_json(temp)
                msg = result.message
            else:
                msg = "未选择文件。"
        elif action == "import_csv":
            upload = request.files.get("upload")
            if upload and upload.filename:
                temp = _save_upload(upload)
                result = config_service.import_csv(temp)
                msg = result.message
            else:
                msg = "未选择文件。"
        return redirect(url_for("recipients", msg=msg))

    payload = config_service.load_config()
    recipients_list = config_service.list_recipients(payload)
    groups = config_service.list_groups(payload)
    return render_template("recipients.html", recipients=recipients_list, groups=groups, msg=_message_from_request())


@app.route("/recipients/export/<fmt>")
def recipients_export(fmt: str) -> Any:
    payload = config_service.load_config()
    if fmt == "json":
        return _render_json(payload, "recipients_config.json")
    if fmt == "csv":
        temp = SCRIPT_DIR / "static" / "recipients_export.csv"
        config_service.export_csv(temp)
        data = temp.read_text(encoding="utf-8")
        response = make_response(data)
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        response.headers["Content-Disposition"] = "attachment; filename=recipients.csv"
        return response
    return redirect(url_for("recipients"))


@app.route("/run", methods=["GET", "POST"])
def run_page() -> str:
    if request.method == "POST":
        msg = ""
        output = ""
        action = request.form.get("action", "")
        group = request.form.get("group", "daily")
        session["run_selected_group"] = group
        result = None
        if action == "spider":
            result = run_service.run_spider(group)
        elif action == "stop_spider":
            result = run_service.stop_spider()
        elif action == "dry_send":
            result = run_service.run_dry_send(group)
        elif action == "send_group":
            result = run_service.run_send(group)
        elif action == "test_send":
            selected = request.form.getlist("selected")
            result = run_service.run_test_send(selected)
        elif action == "clear_lock":
            cleared = lock_service.force_clear_lock()
            msg = "已清除运行锁。" if cleared else "当前没有运行锁。"
        if result:
            if action == "spider" and result.code == "started":
                result_group = str((result.data or {}).get("group", "") or group).strip() or group
                site_count = len((result.data or {}).get("sites", []) or [])
                msg = f"采集任务已启动（后台运行）：分组 {result_group}，站点 {site_count} 个。"
            elif action == "spider" and result.code == "already_running":
                result_group = str((result.data or {}).get("group", "") or "").strip()
                suffix = f"（{result_group}）" if result_group else ""
                msg = f"采集任务正在运行{suffix}，已忽略重复启动请求。"
            elif action == "spider" and not result.ok and result.code == "locked":
                msg = "当前有其他任务占用运行锁，请稍后重试。"
            elif action == "stop_spider" and result.ok:
                msg = "采集任务已停止。"
            elif action == "stop_spider" and not result.ok and result.code == "not_running":
                msg = "当前没有运行中的采集任务。"
            else:
                msg = f"{action} 已执行：{'成功' if result.ok else '失败'}"
            if result.data:
                output = (result.data.get("stdout") or "") + (
                    "\n\n" + result.data.get("stderr", "") if result.data.get("stderr") else ""
                )
                if result.data.get("log_path"):
                    output = (output + "\n\n" if output else "") + f"log: {result.data.get('log_path')}"
                if result.data.get("message"):
                    output = (output + "\n\n" if output else "") + str(result.data.get("message"))
        session["run_msg"] = msg
        session["run_output"] = output
        return redirect(url_for("run_page"))

    msg = str(session.pop("run_msg", "") or "").strip() or _message_from_request()
    output = str(session.pop("run_output", "") or "")
    payload = config_service.load_config()
    recipients_list = config_service.list_recipients(payload)
    groups = config_service.list_groups(payload)
    selected_group = str(session.get("run_selected_group", "daily") or "daily").strip() or "daily"
    if selected_group not in groups and groups:
        selected_group = "daily" if "daily" in groups else groups[0]
    lock_info = _lock_for_ui()
    crawl = report_service.latest_report("crawl_report")
    progress = _build_progress(crawl)
    return render_template(
        "run.html",
        recipients=recipients_list,
        groups=groups,
        msg=msg,
        output=output,
        lock_info=lock_info,
        progress=progress,
        selected_group=selected_group,
    )


@app.route("/targeted", methods=["GET", "POST"])
def targeted_page() -> str:
    msg = ""
    output = ""
    payload = config_service.load_config()
    recipients_list = config_service.list_recipients(payload)
    groups = config_service.list_groups(payload)
    site_names = run_service.list_enabled_site_names()

    if request.method == "POST":
        action = request.form.get("action", "").strip()
        selected_group = request.form.get("group", "daily")
        session["targeted_selected_group"] = selected_group
        form_start = (request.form.get("start_date", "") or "").strip()
        form_end = (request.form.get("end_date", "") or "").strip()
        form_query = (request.form.get("game_query", "") or "").strip()
        form_platforms = request.form.getlist("platforms")
        form_match_mode = (request.form.get("match_mode", "exact") or "exact").strip().lower()
        form_threshold = _to_int(request.form.get("fuzzy_threshold"), 70, 60)
        form_data_mode = (request.form.get("data_mode", "history_plus_realtime") or "history_plus_realtime").strip()
        form_sites = request.form.getlist("sites")
        session["targeted_form"] = {
            "start_date": form_start,
            "end_date": form_end,
            "game_query": form_query,
            "platforms": form_platforms,
            "match_mode": form_match_mode,
            "fuzzy_threshold": form_threshold,
            "data_mode": form_data_mode,
            "sites": form_sites,
        }

        result = None
        if action == "run_targeted":
            result = run_service.run_targeted_query(
                start_date=form_start,
                end_date=form_end,
                platforms=form_platforms,
                game_query=form_query,
                match_mode=form_match_mode,
                fuzzy_threshold=form_threshold,
                data_mode=form_data_mode,
                sites=form_sites,
            )
            if result.code == "started":
                msg = "精准采集任务已启动（后台运行）。"
            elif result.code == "already_running":
                msg = "精准采集任务正在运行，已忽略重复启动。"
            elif result.code == "locked":
                msg = "当前有其他任务占用运行锁，请稍后再试。"
            else:
                msg = f"精准采集任务启动结果：{'成功' if result.ok else '失败'}"
        elif action == "stop_targeted":
            result = run_service.stop_targeted_query()
            if result.ok:
                msg = "精准采集任务已停止。"
            elif result.code == "not_running":
                msg = "当前没有运行中的精准采集任务。"
            else:
                msg = result.message
        elif action == "send_targeted":
            selected = request.form.getlist("selected")
            result_file = (request.form.get("result_file", "") or "").strip()
            subject = (request.form.get("subject", "") or "").strip()
            result = run_service.run_targeted_send(
                group=selected_group,
                selected_emails=selected,
                result_file=result_file,
                subject=subject,
            )
            msg = "精准结果发送完成。" if result.ok else f"精准结果发送失败：{result.message}"
        elif action == "identify_image":
            upload = request.files.get("image_file")
            if upload and upload.filename:
                temp = _save_upload(upload)
                provider = (request.form.get("provider", "") or "").strip()
                temp_api_key = (request.form.get("temp_api_key", "") or "").strip()
                result = run_service.run_targeted_identify_image(
                    str(temp),
                    provider_name=provider or None,
                    temp_api_key=temp_api_key or None,
                )
                if result.ok:
                    parsed = (result.data or {}).get("result", {})
                    best = str(parsed.get("best_guess", "") or "").strip()
                    if best:
                        form = dict(session.get("targeted_form", {}) or {})
                        if not form.get("game_query"):
                            form["game_query"] = best
                        session["targeted_form"] = form
                    msg = "图片识别完成。"
                else:
                    msg = "图片识别失败，请检查 Provider 和 API Key。"
            else:
                msg = "未选择图片文件。"

        if result and result.data:
            output = (result.data.get("stdout") or "") + (
                "\n\n" + result.data.get("stderr", "") if result.data.get("stderr") else ""
            )
            if result.data.get("log_path"):
                output = (output + "\n\n" if output else "") + f"log: {result.data.get('log_path')}"
            if result.data.get("result"):
                output = (output + "\n\n" if output else "") + json.dumps(
                    result.data.get("result"),
                    ensure_ascii=False,
                    indent=2,
                )
        session["targeted_msg"] = msg
        session["targeted_output"] = output
        return redirect(url_for("targeted_page"))

    msg = str(session.pop("targeted_msg", "") or "").strip() or _message_from_request()
    output = str(session.pop("targeted_output", "") or "")
    selected_group = str(session.get("targeted_selected_group", "daily") or "daily").strip() or "daily"
    if selected_group not in groups and groups:
        selected_group = "daily" if "daily" in groups else groups[0]
    form_state = dict(session.get("targeted_form", {}) or {})
    if "platforms" not in form_state:
        form_state["platforms"] = []
    if "sites" not in form_state:
        form_state["sites"] = []
    if "match_mode" not in form_state:
        form_state["match_mode"] = "exact"
    if "fuzzy_threshold" not in form_state:
        form_state["fuzzy_threshold"] = 70
    if "data_mode" not in form_state:
        form_state["data_mode"] = "history_plus_realtime"

    progress = _build_targeted_progress()
    latest_targeted_report = report_service.latest_report("targeted_report")
    latest_targeted_send = report_service.latest_report("targeted_send_report")
    latest_targeted_identify = report_service.latest_report("targeted_identify_report")
    latest_targeted_data = report_service.latest_report_path("targeted_data")

    return render_template(
        "targeted.html",
        msg=msg,
        output=output,
        recipients=recipients_list,
        groups=groups,
        selected_group=selected_group,
        sites=site_names,
        form_state=form_state,
        progress=progress,
        latest_targeted_report=latest_targeted_report,
        latest_targeted_send=latest_targeted_send,
        latest_targeted_identify=latest_targeted_identify,
        latest_targeted_data=(latest_targeted_data.name if latest_targeted_data else ""),
        targeted_report_json=_safe_dump(latest_targeted_report),
        targeted_send_json=_safe_dump(latest_targeted_send),
        targeted_identify_json=_safe_dump(latest_targeted_identify),
    )


@app.route("/reports")
def reports() -> str:
    crawl = _sanitize_for_display(report_service.latest_report("crawl_report"))
    send = _sanitize_for_display(report_service.latest_report("send_report"))
    garble = _sanitize_for_display(report_service.latest_report("garble_report"))
    ai_report = _sanitize_for_display(report_service.latest_report("ai_report"))
    ranked_view = _sanitize_for_display(report_service.build_ranked_report_view())
    targeted_ranked_view = _sanitize_for_display(report_service.build_targeted_ranked_report_view())
    crawl_json = _safe_dump(crawl)
    send_json = _safe_dump(send)
    garble_json = _safe_dump(garble)
    ai_json = _safe_dump(ai_report)

    crawl_summary = _summarize_crawl(crawl)
    send_summary = _summarize_send(send)
    garble_summary = _summarize_garble(garble)
    ai_summary = _summarize_ai(ai_report)
    progress = _build_progress(crawl)
    site_rows = _build_site_rows(crawl)
    return render_template(
        "reports.html",
        crawl_json=crawl_json,
        send_json=send_json,
        garble_json=garble_json,
        ai_json=ai_json,
        crawl_summary=crawl_summary,
        send_summary=send_summary,
        garble_summary=garble_summary,
        ai_summary=ai_summary,
        progress=progress,
        site_rows=site_rows,
        ranked_view=ranked_view,
        targeted_ranked_view=targeted_ranked_view,
    )


@app.route("/ai-settings", methods=["GET", "POST"])
def ai_settings() -> str:
    msg = ""
    output = ""
    cfg = ai_config_service.load_config()
    provider_names = ai_config_service.list_provider_names(cfg)
    selected_provider = request.values.get("provider", "").strip() or str(cfg.get("default_provider", "")).strip()
    if selected_provider not in provider_names and provider_names:
        selected_provider = provider_names[0]

    if request.method == "POST":
        action = request.form.get("action", "").strip()
        if action == "save":
            cfg["enabled"] = bool(request.form.get("enabled"))
            if selected_provider:
                cfg["default_provider"] = selected_provider
            cfg["prompt_template"] = (request.form.get("prompt_template", "") or "insight_v1").strip() or "insight_v1"
            providers = cfg.get("providers", {})
            if not isinstance(providers, dict):
                providers = {}
            provider_cfg = providers.get(selected_provider, {})
            if not isinstance(provider_cfg, dict):
                provider_cfg = {}
            provider_cfg["enabled"] = bool(request.form.get("provider_enabled"))
            provider_cfg["base_url"] = (request.form.get("base_url", "") or "").strip()
            provider_cfg["model"] = (request.form.get("model", "") or "").strip()
            provider_cfg["api_key_env"] = (request.form.get("api_key_env", "") or "").strip()
            provider_cfg["timeout_seconds"] = _to_int(request.form.get("timeout_seconds"), 30, 5)
            provider_cfg["retry_times"] = _to_int(request.form.get("retry_times"), 2, 0)
            provider_cfg["max_items"] = _to_int(request.form.get("max_items"), 25, 1)
            provider_cfg["max_chars_per_item"] = _to_int(request.form.get("max_chars_per_item"), 1200, 200)
            provider_cfg["temperature"] = _to_float(request.form.get("temperature"), 0.2, 0.0, 1.5)
            providers[selected_provider] = provider_cfg
            cfg["providers"] = providers
            result = ai_config_service.save_config(cfg)
            msg = result.message
            cfg = ai_config_service.load_config()
        elif action == "test":
            temp_api_key = (request.form.get("temp_api_key", "") or "").strip()
            ok, reason, detail = ai_service.test_provider_connectivity(
                provider_name=selected_provider,
                override_key=temp_api_key or None,
            )
            msg = "连接测试通过。" if ok else f"连接测试失败：{reason}"
            output = json.dumps(detail, ensure_ascii=False, indent=2)
        elif action == "run_ai":
            result = run_service.run_ai_enrich(selected_provider)
            if result.code == "started":
                msg = "AI 解读任务已启动（后台运行）。"
            elif result.code == "already_running":
                msg = "AI 解读任务正在运行，已忽略重复启动请求。"
            elif result.code == "locked":
                msg = "当前有其他任务占用运行锁，请稍后再试。"
            else:
                msg = f"AI 解读执行结果：{'成功' if result.ok else '失败'}"
            if result.data:
                output = (result.data.get("stdout") or "") + (
                    "\n\n" + result.data.get("stderr", "") if result.data.get("stderr") else ""
                )
                if result.data.get("log_path"):
                    output = (output + "\n\n" if output else "") + f"log: {result.data.get('log_path')}"

    provider_cfg = {}
    providers = cfg.get("providers", {})
    if isinstance(providers, dict) and isinstance(providers.get(selected_provider), dict):
        provider_cfg = dict(providers.get(selected_provider))
    ai_progress = _build_ai_progress()

    return render_template(
        "ai_settings.html",
        msg=msg or _message_from_request(),
        output=output,
        cfg=cfg,
        provider_names=provider_names,
        selected_provider=selected_provider,
        provider_cfg=provider_cfg,
        ai_progress=ai_progress,
    )


def _safe_dump(payload: Any) -> str:
    if payload is None:
        return "null"
    try:
        return json.dumps(_sanitize_for_display(payload), ensure_ascii=False, indent=2)
    except Exception:
        return "null"


def _sanitize_for_display(payload: Any) -> Any:
    if isinstance(payload, str):
        cleaned = _sanitize_display_text(payload)
        return cleaned or payload
    if isinstance(payload, list):
        return [_sanitize_for_display(item) for item in payload]
    if isinstance(payload, dict):
        return {key: _sanitize_for_display(value) for key, value in payload.items()}
    return payload


def _summarize_crawl(report: dict[str, Any] | None) -> str:
    if not report:
        return "暂无采集报告。"
    sites = report.get("sites", {}) if isinstance(report.get("sites"), dict) else {}
    total_kept = sum(int(v.get("items_kept", 0)) for v in sites.values() if isinstance(v, dict))
    total_filtered = sum(int(v.get("items_filtered", 0)) for v in sites.values() if isinstance(v, dict))
    active_sites = sum(1 for v in sites.values() if isinstance(v, dict) and int(v.get("items_kept", 0)) > 0)
    return (
        f"条目保留 {total_kept}，过滤 {total_filtered}，有效站点 {active_sites}，"
        f"完成时间 {report.get('end_time', 'n/a')}"
    )


def _summarize_send(report: dict[str, Any] | None) -> str:
    if not report:
        return "暂无发送报告。"
    return (
        f"分组 {report.get('group', 'n/a')}，发送 {report.get('success_count', 0)}，"
        f"失败 {report.get('failed_count', 0)}，完成时间 {report.get('finished_at', 'n/a')}"
    )


def _summarize_garble(report: dict[str, Any] | None) -> str:
    if not report:
        return "暂无乱码报告。"
    issue = report.get("issue_count")
    if issue is None:
        stats = report.get("garble_stats", {}) if isinstance(report.get("garble_stats"), dict) else {}
        issue = stats.get("hit_count", 0)
    return f"异常 {issue}，生成时间 {report.get('generated_at', report.get('end_time', 'n/a'))}"


def _summarize_ai(report: dict[str, Any] | None) -> str:
    if not report:
        return "暂无 AI 报告。"
    return (
        f"Provider={report.get('provider', 'n/a')}, "
        f"success={report.get('success_count', 0)}, "
        f"failed={report.get('failed_count', 0)}, "
        f"finished_at={report.get('finished_at', 'n/a')}"
    )


def _build_progress(crawl: dict[str, Any] | None) -> dict[str, Any]:
    lock_info = _lock_for_ui()
    live = progress_service.load_progress() or {}
    live_running = bool(live.get("running", False))
    lock_alive = bool(lock_info) and bool(lock_info.get("_pid_alive", True))
    lock_stale = bool(lock_info) and bool(lock_info.get("_stale", False))
    terminal_phase = str(live.get("phase", "")).strip().lower() in {"done", "failed", "stopped"}
    running = bool(lock_info) and lock_alive and (not lock_stale)
    if not running and live_running:
        updated_at = str(live.get("updated_at", "")).strip()
        try:
            from datetime import datetime

            updated = datetime.fromisoformat(updated_at)
            fresh = (datetime.now() - updated).total_seconds() <= 120
        except Exception:
            fresh = False
        running = fresh
    if terminal_phase and not live_running:
        running = False
    started_at = (lock_info.get("started_at") if lock_info else None) or str(live.get("started_at", "") or "")
    elapsed = None
    if started_at:
        try:
            from datetime import datetime

            started = datetime.fromisoformat(started_at)
            elapsed = int((datetime.now() - started).total_seconds())
        except Exception:
            elapsed = None
    last_report_time = None
    if crawl:
        last_report_time = crawl.get("end_time") or crawl.get("end_time_local")
    try:
        percent = int(live.get("percent", 0))
    except Exception:
        percent = 0
    if not running and percent <= 0:
        phase = str(live.get("phase", "")).strip().lower()
        percent = 100 if phase == "done" else 0
    percent = max(0, min(100, percent))

    phase = str(live.get("phase", "")).strip().lower()
    display_message = str(live.get("message", ""))
    if not running and phase == "stopped":
        percent = 0
        display_message = "当前空闲（上次任务已停止）。"
    elif not running and phase == "failed" and not display_message:
        percent = 0
        display_message = "当前空闲（上次任务失败）。"

    processed_candidates = None
    total_candidates = None
    try:
        if live.get("processed_candidates") is not None:
            processed_candidates = int(live.get("processed_candidates"))
    except Exception:
        processed_candidates = None
    try:
        if live.get("total_candidates") is not None:
            total_candidates = int(live.get("total_candidates"))
    except Exception:
        total_candidates = None

    return {
        "running": running,
        "action": live.get("action") or (lock_info.get("action") if lock_info else "idle"),
        "group": str(live.get("group") or (lock_info.get("group") if lock_info else "") or ""),
        "started_at": started_at,
        "elapsed_seconds": elapsed,
        "last_report_time": last_report_time,
        "phase": str(live.get("phase", "")),
        "percent": percent,
        "message": display_message,
        "processed_candidates": processed_candidates,
        "total_candidates": total_candidates,
        "sites": live.get("sites", []) if isinstance(live.get("sites"), list) else [],
        "workers": live.get("workers", {}) if isinstance(live.get("workers"), dict) else {},
    }


def _build_ai_progress() -> dict[str, Any]:
    lock_info = _lock_for_ui()
    live = ai_progress_service.load_progress() or {}
    lock_running = (
        bool(lock_info)
        and lock_info.get("action") == "ai_enrich"
        and bool(lock_info.get("_pid_alive", True))
        and not bool(lock_info.get("_stale", False))
    )
    running = lock_running or bool(live.get("running", False))

    try:
        percent = int(live.get("percent", 0))
    except Exception:
        percent = 0
    percent = max(0, min(100, percent))

    try:
        processed = int(live.get("processed_count", 0))
    except Exception:
        processed = 0
    try:
        total = int(live.get("total_targets", 0))
    except Exception:
        total = 0

    return {
        "running": running,
        "phase": str(live.get("phase", "") or ("running" if running else "")),
        "percent": percent,
        "message": str(live.get("message", "") or ""),
        "processed_count": processed,
        "total_targets": total,
        "provider": str(live.get("provider", "") or ""),
        "model": str(live.get("model", "") or ""),
        "current_item": str(live.get("current_item", "") or ""),
        "success_count": int(live.get("success_count", 0) or 0),
        "failed_count": int(live.get("failed_count", 0) or 0),
        "report_file": str(live.get("report_file", "") or ""),
        "sidecar_file": str(live.get("sidecar_file", "") or ""),
    }


def _build_targeted_progress() -> dict[str, Any]:
    lock_info = _lock_for_ui()
    live = targeted_progress_service.load_progress() or {}
    lock_running = (
        bool(lock_info)
        and lock_info.get("action") == "targeted_spider"
        and bool(lock_info.get("_pid_alive", True))
        and not bool(lock_info.get("_stale", False))
    )
    running = lock_running or bool(live.get("running", False))
    try:
        percent = int(live.get("percent", 0))
    except Exception:
        percent = 0
    percent = max(0, min(100, percent))
    if not running and str(live.get("phase", "")).strip().lower() == "done":
        percent = 100
    return {
        "running": running,
        "phase": str(live.get("phase", "") or ("running" if running else "")),
        "percent": percent,
        "message": str(live.get("message", "") or ""),
        "started_at": str(live.get("started_at", "") or (lock_info.get("started_at", "") if lock_info else "") or ""),
        "run_id": str(live.get("run_id", "") or ""),
        "data_file": str(live.get("data_file", "") or ""),
        "report_file": str(live.get("report_file", "") or ""),
        "request": live.get("request", {}) if isinstance(live.get("request"), dict) else {},
    }


def _build_site_rows(crawl: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not crawl or not isinstance(crawl.get("sites"), dict):
        return rows
    sites = crawl.get("sites", {})
    for name, info in sites.items():
        if not isinstance(info, dict):
            continue
        rows.append(
            {
                "name": name,
                "list_pages": info.get("list_pages", 0),
                "detail_pages": info.get("detail_pages", 0),
                "kept": info.get("items_kept", 0),
                "filtered": info.get("items_filtered", 0),
                "failed": info.get("failed_requests", 0),
                "error": info.get("last_error", ""),
            }
        )
    rows.sort(key=lambda x: str(x.get("name", "")))
    return rows


def _save_upload(upload) -> Path:
    data_dir = SCRIPT_DIR.parent / "原始数据"
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / f"upload_{upload.filename}"
    upload.save(str(target))
    return target


def _to_int(raw: Any, fallback: int, minimum: int) -> int:
    try:
        value = int(str(raw).strip())
    except Exception:
        value = fallback
    return max(minimum, value)


def _to_float(raw: Any, fallback: float, low: float, high: float) -> float:
    try:
        value = float(str(raw).strip())
    except Exception:
        value = fallback
    if value < low:
        value = low
    if value > high:
        value = high
    return value


def main() -> None:
    app.run(host="127.0.0.1", port=5000, debug=False)


if __name__ == "__main__":
    main()

import json
import logging
import os
import re
import time
from datetime import datetime

_logger = logging.getLogger(__name__)

from flask import Blueprint, render_template, request, jsonify, Response

from services.state import auto_assign_state, auto_assign_lock, HISTORICO_DIR

historico_bp = Blueprint("historico", __name__)


def _parse_log_stats(lines):
    """Extrae estadísticas de un log de sesión."""
    stats = {
        "total_ciclos": 0,
        "total_asignados": 0,
        "por_analista": {},
        "por_severidad": {},
        "duracion": "",
        "inicio": "",
        "fin": "",
        "tickets_detectados": 0,
        "por_hora": {},
        "asignaciones": [],
        "resumen": {},
        "total_resueltos": 0,
        "total_pendientes_cierre": 0,
    }

    re_assign = re.compile(
        r'\[(\w+)\]\s+(\d+)\s+ticket\(s\)\s+\((.+?)\)\s+→\s+(\S+)\s+\('
    )
    re_ticket_nums = re.compile(r'Nº:\s*(.+)$')
    re_ciclo = re.compile(r'Ciclo:\s+(\d+)\s+tickets?\s+→')
    re_completado = re.compile(r'Ciclo completado:\s+(\d+)\s+ticket')
    re_ts = re.compile(r'^\[(\d{2}):(\d{2}):(\d{2})\]')
    re_resumen = re.compile(
        r'(\S+):\s+(\d+)\s+asignados,\s+(\d+)\s+resueltos\s+\((\d+)%\),\s+(\d+)\s+pendientes'
    )
    re_total_resumen = re.compile(
        r'Total:\s+(\d+)\s+asignados\s+\|\s+(\d+)\s+resueltos\s+'
        r'\((\d+)%\)\s+\|\s+(\d+)\s+pendientes'
    )

    for line in lines:
        if line.startswith("Inicio:"):
            stats["inicio"] = line.split("Inicio:", 1)[1].strip()
        elif line.startswith("Fin:"):
            stats["fin"] = line.split("Fin:", 1)[1].strip()

        m_ciclo = re_ciclo.search(line)
        if m_ciclo:
            stats["total_ciclos"] += 1
            stats["tickets_detectados"] += int(m_ciclo.group(1))

        m_comp = re_completado.search(line)
        if m_comp:
            stats["total_asignados"] += int(m_comp.group(1))

        m_assign = re_assign.search(line)
        if m_assign:
            sev = m_assign.group(1)
            count = int(m_assign.group(2))
            customer = m_assign.group(3)
            analyst = m_assign.group(4)
            stats["por_analista"][analyst] = stats["por_analista"].get(analyst, 0) + count
            stats["por_severidad"][sev] = stats["por_severidad"].get(sev, 0) + count
            m_ts = re_ts.match(line)
            hora = m_ts.group(1) if m_ts else "??"
            stats["por_hora"][hora] = stats["por_hora"].get(hora, 0) + count
            ticket_nums = []
            m_nums = re_ticket_nums.search(line)
            if m_nums:
                ticket_nums = [n.strip() for n in m_nums.group(1).split(",") if n.strip()]
            stats["asignaciones"].append({
                "hora": f"{hora}:{m_ts.group(2)}" if m_ts else "??:??",
                "sev": sev, "count": count,
                "analyst": analyst, "customer": customer,
                "tickets": ticket_nums,
            })

        m_res = re_resumen.search(line)
        if m_res:
            name = m_res.group(1)
            stats["resumen"][name] = {
                "asignados": int(m_res.group(2)),
                "resueltos": int(m_res.group(3)),
                "pct": int(m_res.group(4)),
                "pendientes": int(m_res.group(5)),
            }
            m_stale = re.search(r'(\d+)\s+estancados', line)
            if m_stale:
                stats["resumen"][name]["estancados"] = int(m_stale.group(1))

        m_total = re_total_resumen.search(line)
        if m_total:
            stats["total_resueltos"] = int(m_total.group(2))
            stats["total_pendientes_cierre"] = int(m_total.group(4))

    if stats["inicio"] and stats["fin"]:
        try:
            fmt = "%d/%m/%Y %H:%M:%S"
            t0 = datetime.strptime(stats["inicio"], fmt)
            t1 = datetime.strptime(stats["fin"], fmt)
            delta = t1 - t0
            total_min = int(delta.total_seconds() // 60)
            h, m = divmod(total_min, 60)
            stats["duracion"] = f"{h}h {m:02d}m" if h else f"{m}m"
        except Exception:
            _logger.debug("No se pudo calcular duración del log")

    stats["por_analista"] = dict(
        sorted(stats["por_analista"].items(), key=lambda x: x[1], reverse=True)
    )

    return stats


def _read_log_safe(rel_path):
    """Lee un fichero de log con validación de path traversal."""
    from pathlib import Path
    base = Path(HISTORICO_DIR).resolve()
    target = (base / rel_path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return None
    try:
        with open(target, "r", encoding="utf-8") as f:
            return [l.rstrip() for l in f.readlines()]
    except Exception:
        return None


@historico_bp.route("/historico")
def historico_view():
    """Visualizador de logs históricos de sesiones de auto-asignación."""
    tree = []
    if os.path.isdir(HISTORICO_DIR):
        years = sorted(os.listdir(HISTORICO_DIR), reverse=True)
        for y in years:
            year_path = os.path.join(HISTORICO_DIR, y)
            if not os.path.isdir(year_path):
                continue
            months_data = []
            month_dirs = sorted(os.listdir(year_path), reverse=True)
            for m_dir in month_dirs:
                month_path = os.path.join(year_path, m_dir)
                if not os.path.isdir(month_path):
                    continue
                logs = []
                for f in sorted(os.listdir(month_path), reverse=True):
                    if not f.endswith(".log"):
                        continue
                    name = f[:-4]
                    parts = name.split("_", 1)
                    day = parts[0] if parts else name
                    hours = parts[1].replace("-", " → ") if len(parts) > 1 else ""
                    if hours:
                        h = hours.replace(" → ", "-")
                        segments = h.split("-")
                        if len(segments) == 2 and len(segments[0]) == 4 and len(segments[1]) == 4:
                            hours = f"{segments[0][:2]}:{segments[0][2:]} → {segments[1][:2]}:{segments[1][2:]}"
                    rel_path = f"{y}/{m_dir}/{f}"
                    logs.append({"path": rel_path, "day": day, "hours": hours})
                if logs:
                    month_label = m_dir.split("-", 1)[1].capitalize() if "-" in m_dir else m_dir
                    months_data.append((month_label, logs))
            if months_data:
                tree.append((y, months_data))

    selected = request.args.get("file", "")
    lines = []
    selected_label = ""
    if selected:
        from pathlib import Path
        base = Path(HISTORICO_DIR).resolve()
        target = (base / selected).resolve()
        if target.is_relative_to(base) and target.is_file():
            try:
                with open(target, "r", encoding="utf-8") as f:
                    lines = [l.rstrip() for l in f.readlines()]
                selected_label = target.name
            except Exception:
                _logger.exception("Error leyendo log seleccionado")

    stats = _parse_log_stats(lines) if lines else {}

    return render_template(
        "historico.html",
        tree=tree,
        selected=selected,
        selected_label=selected_label,
        lines=lines,
        stats=stats,
    )


@historico_bp.route("/api/historico/log")
def api_historico_log():
    """AJAX: devuelve contenido y stats de un log."""
    file_path = request.args.get("file", "")
    lines = _read_log_safe(file_path) if file_path else None
    if lines is None:
        return jsonify({"error": "Archivo no encontrado"}), 404
    stats = _parse_log_stats(lines)
    with auto_assign_lock:
        active_file = auto_assign_state.get("session_log_file", "")
    is_active = bool(active_file and file_path.replace("/", os.sep) in (active_file or ""))
    return jsonify({"lines": lines, "stats": stats, "is_active": is_active,
                     "label": os.path.basename(file_path)})


@historico_bp.route("/api/historico/summary")
def api_historico_summary():
    """Dashboard: stats agregadas de todas las sesiones de un mes (o todas)."""
    year = request.args.get("year", "")
    month = request.args.get("month", "")

    all_stats = []
    if not os.path.isdir(HISTORICO_DIR):
        return jsonify({"sessions": 0})

    years = [year] if year else sorted(os.listdir(HISTORICO_DIR), reverse=True)
    for y in years:
        year_path = os.path.join(HISTORICO_DIR, y)
        if not os.path.isdir(year_path):
            continue
        month_dirs = [month] if month else sorted(os.listdir(year_path))
        for m_dir in month_dirs:
            month_path = os.path.join(year_path, m_dir)
            if not os.path.isdir(month_path):
                continue
            for f in sorted(os.listdir(month_path)):
                if not f.endswith(".log"):
                    continue
                fpath = os.path.join(month_path, f)
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        lines = [l.rstrip() for l in fh.readlines()]
                    s = _parse_log_stats(lines)
                    s["file"] = os.path.join(y, m_dir, f)
                    s["filename"] = f
                    all_stats.append(s)
                except Exception:
                    _logger.exception("Error parseando log %s", fpath)

    agg = {
        "sessions": len(all_stats),
        "total_asignados": sum(s["total_asignados"] for s in all_stats),
        "total_ciclos": sum(s["total_ciclos"] for s in all_stats),
        "total_detectados": sum(s["tickets_detectados"] for s in all_stats),
        "por_analista": {},
        "por_severidad": {},
        "por_hora": {},
        "por_dia": [],
    }
    for s in all_stats:
        for a, c in s.get("por_analista", {}).items():
            agg["por_analista"][a] = agg["por_analista"].get(a, 0) + c
        for sv, c in s.get("por_severidad", {}).items():
            agg["por_severidad"][sv] = agg["por_severidad"].get(sv, 0) + c
        for h, c in s.get("por_hora", {}).items():
            agg["por_hora"][h] = agg["por_hora"].get(h, 0) + c
        fname = s.get("filename", "")
        day_part = fname.split("_")[0] if "_" in fname else ""
        hours_part = fname[:-4].split("_", 1)[1] if "_" in fname else ""
        agg["por_dia"].append({
            "file": s["file"],
            "day": day_part,
            "hours": hours_part,
            "assigned": s["total_asignados"],
            "detected": s["tickets_detectados"],
            "ciclos": s["total_ciclos"],
        })

    agg["por_analista"] = dict(sorted(agg["por_analista"].items(), key=lambda x: x[1], reverse=True))
    agg["por_dia"].sort(key=lambda x: x["file"])
    return jsonify(agg)


@historico_bp.route("/api/historico/compare")
def api_historico_compare():
    """Compara N sesiones seleccionadas."""
    files = request.args.getlist("files")
    if not files:
        return jsonify({"error": "No files"}), 400
    sessions = []
    all_analysts = set()
    all_sevs = set()
    for fp in files[:10]:
        lines = _read_log_safe(fp)
        if lines is None:
            continue
        s = _parse_log_stats(lines)
        label = os.path.basename(fp)[:-4] if fp.endswith(".log") else fp
        parts = label.split("_", 1)
        if len(parts) == 2 and len(parts[1]) >= 9:
            h = parts[1]
            label = f"{parts[0]} ({h[:2]}:{h[2:4]}-{h[5:7]}:{h[7:9]})"
        sessions.append({"label": label, "file": fp, "stats": s})
        all_analysts.update(s.get("por_analista", {}).keys())
        all_sevs.update(s.get("por_severidad", {}).keys())
    return jsonify({"sessions": sessions, "analysts": sorted(all_analysts),
                     "severities": sorted(all_sevs)})


@historico_bp.route("/api/historico/export")
def api_historico_export():
    """Exporta las stats de una sesión como Excel (.xlsx) con estilo y gráficos."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.chart import BarChart, PieChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.series import DataPoint

    file_path = request.args.get("file", "")
    lines = _read_log_safe(file_path) if file_path else None
    if lines is None:
        return "Archivo no encontrado", 404
    stats = _parse_log_stats(lines)

    OTRS_BASE = "https://otrs.alhambra-eidos.es/otrs/index.pl?Action=AgentTicketZoom;TicketNumber="

    # ── Paleta de colores ──
    PRIMARY = "5B6273"
    PRIMARY_DARK = "474D5E"
    ACCENT = "BF8D07"
    BG = "F6F7F6"
    WHITE = "FFFFFF"
    TEXT_DARK = "2D2F36"
    TEXT_LIGHT = "6B6E7A"
    BORDER_CLR = "E2E3E5"

    SEV_COLORS = {
        "CRITICAL": "7B1FA2", "HIGH": "C62828",
        "MEDIUM": "E65100", "LOW": "2E7D32",
    }

    thin_border = Border(
        left=Side(style="thin", color=BORDER_CLR),
        right=Side(style="thin", color=BORDER_CLR),
        top=Side(style="thin", color=BORDER_CLR),
        bottom=Side(style="thin", color=BORDER_CLR),
    )
    header_font = Font(name="Calibri", bold=True, color=WHITE, size=11)
    header_fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center")
    subtitle_font = Font(name="Calibri", bold=True, color=PRIMARY, size=11)
    title_font = Font(name="Calibri", bold=True, color=PRIMARY_DARK, size=14)
    data_font = Font(name="Calibri", color=TEXT_DARK, size=11)
    muted_font = Font(name="Calibri", color=TEXT_LIGHT, size=10)
    data_align = Alignment(horizontal="center", vertical="center")
    left_align = Alignment(horizontal="left", vertical="center")
    bg_fill = PatternFill(start_color=BG, end_color=BG, fill_type="solid")
    white_fill = PatternFill(start_color=WHITE, end_color=WHITE, fill_type="solid")
    link_font = Font(name="Calibri", color="1565C0", underline="single", size=10)

    def style_header_row(ws, row, cols):
        for c in range(1, cols + 1):
            cell = ws.cell(row=row, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = thin_border

    def style_data_cell(ws, row, col, center=True):
        cell = ws.cell(row=row, column=col)
        cell.font = data_font
        cell.alignment = data_align if center else left_align
        cell.border = thin_border
        if row % 2 == 0:
            cell.fill = bg_fill
        else:
            cell.fill = white_fill
        return cell

    wb = Workbook()

    # ═══════ HOJA 1: Resumen ═══════
    ws1 = wb.active
    ws1.title = "Resumen"
    ws1.sheet_properties.tabColor = PRIMARY

    ws1.merge_cells("A1:D1")
    c = ws1["A1"]
    c.value = "OTRS BOT — Informe de Sesión"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=16)
    c.fill = PatternFill(start_color=PRIMARY_DARK, end_color=PRIMARY_DARK, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[1].height = 36

    ws1.merge_cells("A2:D2")
    c = ws1["A2"]
    c.value = os.path.basename(file_path)
    c.font = Font(name="Calibri", color=WHITE, size=11)
    c.fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[2].height = 24

    ws1.row_dimensions[3].height = 6

    kpi_labels = ["Asignados", "Resueltos", "Detectados", "Ciclos", "Duración"]
    total_res = stats.get("total_resueltos", 0)
    total_asig = stats.get("total_asignados", 0)
    pct_str = f"{round(total_res / total_asig * 100)}%" if total_asig and total_res else "—"
    kpi_values = [
        total_asig,
        f"{total_res} ({pct_str})" if total_res else "—",
        stats.get("tickets_detectados", 0),
        stats.get("total_ciclos", 0),
        stats.get("duracion", "—"),
    ]
    for i, (lbl, val) in enumerate(zip(kpi_labels, kpi_values), start=1):
        cell_val = ws1.cell(row=4, column=i, value=val)
        cell_val.font = Font(name="Calibri", bold=True, color=ACCENT, size=18)
        cell_val.alignment = Alignment(horizontal="center", vertical="center")
        cell_val.border = thin_border
        cell_val.fill = white_fill
        cell_lbl = ws1.cell(row=5, column=i, value=lbl)
        cell_lbl.font = Font(name="Calibri", color=TEXT_LIGHT, size=9)
        cell_lbl.alignment = Alignment(horizontal="center", vertical="center")
        cell_lbl.border = thin_border
        cell_lbl.fill = white_fill
    ws1.row_dimensions[4].height = 32
    ws1.row_dimensions[5].height = 18

    resumen_data = [
        ("Sesión", os.path.basename(file_path)),
        ("Inicio", stats.get("inicio", "")),
        ("Fin", stats.get("fin", "")),
    ]
    start_row = 7
    for i, (label, value) in enumerate(resumen_data, start=start_row):
        cl = ws1.cell(row=i, column=1, value=label)
        cl.font = subtitle_font
        cl.alignment = left_align
        cl.border = thin_border
        cl.fill = bg_fill
        cv = ws1.cell(row=i, column=2, value=value)
        cv.font = data_font
        cv.alignment = data_align
        cv.border = thin_border
        cv.fill = white_fill

    ws1.column_dimensions["A"].width = 22
    ws1.column_dimensions["B"].width = 28
    ws1.column_dimensions["C"].width = 22
    ws1.column_dimensions["D"].width = 22
    ws1.column_dimensions["E"].width = 16

    resumen_analysts = stats.get("resumen", {})
    has_resumen = bool(resumen_analysts)

    # ── Tabla: por analista ──
    row_offset = start_row + len(resumen_data) + 1
    ws1.cell(row=row_offset, column=1, value="Asignaciones por Analista").font = title_font
    row_offset += 1
    if has_resumen:
        an_headers = ["Analista", "Asignados", "Resueltos", "% Resolución", "Pendientes"]
    else:
        an_headers = ["Analista", "Tickets asignados", "% del total"]
    for i, h in enumerate(an_headers, 1):
        ws1.cell(row=row_offset, column=i, value=h)
    style_header_row(ws1, row_offset, len(an_headers))
    ws1.row_dimensions[row_offset].height = 26
    row_offset += 1
    total_assigned = stats.get("total_asignados", 0) or 1
    for analyst, count in stats.get("por_analista", {}).items():
        short_name = analyst.split("@")[0]
        name_parts = short_name.replace(".", " ").title()
        style_data_cell(ws1, row_offset, 1, center=False).value = name_parts
        style_data_cell(ws1, row_offset, 2).value = count
        if has_resumen and short_name in resumen_analysts:
            r = resumen_analysts[short_name]
            style_data_cell(ws1, row_offset, 3).value = r["resueltos"]
            pct_cell = style_data_cell(ws1, row_offset, 4)
            pct_cell.value = r["pct"] / 100
            pct_cell.number_format = '0%'
            if r["pct"] < 50:
                pct_cell.font = Font(name="Calibri", bold=True, color="C62828", size=11)
            elif r["pct"] < 75:
                pct_cell.font = Font(name="Calibri", bold=True, color="E65100", size=11)
            else:
                pct_cell.font = Font(name="Calibri", bold=True, color="2E7D32", size=11)
            style_data_cell(ws1, row_offset, 5).value = r["pendientes"]
        else:
            pct_cell = style_data_cell(ws1, row_offset, 3)
            pct_cell.value = count / total_assigned
            pct_cell.number_format = '0.0%'
        row_offset += 1

    # ── Tabla: por severidad ──
    row_offset += 1
    ws1.cell(row=row_offset, column=1, value="Distribución por Severidad").font = title_font
    row_offset += 1
    sev_headers = ["Severidad", "Tickets", "% del total"]
    for i, h in enumerate(sev_headers, 1):
        ws1.cell(row=row_offset, column=i, value=h)
    style_header_row(ws1, row_offset, 3)
    ws1.row_dimensions[row_offset].height = 26
    row_offset += 1
    for sev, count in stats.get("por_severidad", {}).items():
        c1 = style_data_cell(ws1, row_offset, 1, center=False)
        c1.value = sev
        sev_color = SEV_COLORS.get(sev.upper(), PRIMARY)
        c1.font = Font(name="Calibri", bold=True, color=sev_color, size=11)
        style_data_cell(ws1, row_offset, 2).value = count
        pct_cell = style_data_cell(ws1, row_offset, 3)
        pct_cell.value = count / total_assigned
        pct_cell.number_format = '0.0%'
        row_offset += 1

    # ── Tabla: por hora ──
    por_hora = stats.get("por_hora", {})
    if por_hora:
        row_offset += 1
        ws1.cell(row=row_offset, column=1, value="Actividad por Hora").font = title_font
        row_offset += 1
        hr_headers = ["Hora", "Tickets"]
        for i, h in enumerate(hr_headers, 1):
            ws1.cell(row=row_offset, column=i, value=h)
        style_header_row(ws1, row_offset, 2)
        ws1.row_dimensions[row_offset].height = 26
        row_offset += 1
        for hora, cnt in sorted(por_hora.items()):
            style_data_cell(ws1, row_offset, 1).value = f"{hora}:00"
            style_data_cell(ws1, row_offset, 2).value = cnt
            row_offset += 1

    # ═══════ HOJA 2: Detalle de Asignaciones ═══════
    ws2 = wb.create_sheet("Detalle")
    ws2.sheet_properties.tabColor = ACCENT

    ws2.merge_cells("A1:G1")
    c = ws2["A1"]
    c.value = "Detalle de Asignaciones"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=14)
    c.fill = PatternFill(start_color=ACCENT, end_color=ACCENT, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws2.row_dimensions[1].height = 32

    headers = ["#", "Hora", "Severidad", "Tickets", "Analista", "Cliente", "Abrir en OTRS"]
    for i, h in enumerate(headers, 1):
        ws2.cell(row=2, column=i, value=h)
    style_header_row(ws2, 2, len(headers))
    ws2.row_dimensions[2].height = 26

    asignaciones = stats.get("asignaciones", [])
    detail_row = 3
    for assign_idx, a in enumerate(asignaciones):
        ticket_nums = a.get("tickets", [])
        if not ticket_nums:
            style_data_cell(ws2, detail_row, 1).value = assign_idx + 1
            style_data_cell(ws2, detail_row, 2).value = a["hora"]
            sev_cell = style_data_cell(ws2, detail_row, 3, center=False)
            sev_cell.value = a["sev"]
            sev_clr = SEV_COLORS.get(a["sev"].upper(), PRIMARY)
            sev_cell.font = Font(name="Calibri", bold=True, color=sev_clr, size=11)
            style_data_cell(ws2, detail_row, 4).value = a["count"]
            name_parts = a["analyst"].split("@")[0].replace(".", " ").title()
            style_data_cell(ws2, detail_row, 5, center=False).value = name_parts
            style_data_cell(ws2, detail_row, 6, center=False).value = a["customer"]
            style_data_cell(ws2, detail_row, 7).value = "—"
            detail_row += 1
        else:
            for t_idx, tnum in enumerate(ticket_nums):
                style_data_cell(ws2, detail_row, 1).value = assign_idx + 1
                style_data_cell(ws2, detail_row, 2).value = a["hora"]
                sev_cell = style_data_cell(ws2, detail_row, 3, center=False)
                sev_cell.value = a["sev"]
                sev_clr = SEV_COLORS.get(a["sev"].upper(), PRIMARY)
                sev_cell.font = Font(name="Calibri", bold=True, color=sev_clr, size=11)
                style_data_cell(ws2, detail_row, 4).value = 1
                name_parts = a["analyst"].split("@")[0].replace(".", " ").title()
                style_data_cell(ws2, detail_row, 5, center=False).value = name_parts
                style_data_cell(ws2, detail_row, 6, center=False).value = a["customer"]
                link_cell = style_data_cell(ws2, detail_row, 7)
                link_cell.value = f"Ticket {tnum}"
                link_cell.hyperlink = f"{OTRS_BASE}{tnum}"
                link_cell.font = link_font
                detail_row += 1

    ws2.column_dimensions["A"].width = 5
    ws2.column_dimensions["B"].width = 10
    ws2.column_dimensions["C"].width = 14
    ws2.column_dimensions["D"].width = 10
    ws2.column_dimensions["E"].width = 24
    ws2.column_dimensions["F"].width = 16
    ws2.column_dimensions["G"].width = 28

    if asignaciones:
        total_r = detail_row
        dark_fill = PatternFill(start_color=PRIMARY_DARK, end_color=PRIMARY_DARK, fill_type="solid")
        dark_font = Font(name="Calibri", bold=True, color=WHITE, size=11)
        for cc in range(1, len(headers) + 1):
            cell = ws2.cell(row=total_r, column=cc)
            cell.fill = dark_fill
            cell.border = thin_border
            cell.font = dark_font
            cell.alignment = data_align
        ws2.cell(row=total_r, column=3, value="TOTAL").alignment = Alignment(
            horizontal="right", vertical="center")
        total_cell = ws2.cell(row=total_r, column=4,
                              value=sum(a["count"] for a in asignaciones))
        total_cell.font = Font(name="Calibri", bold=True, color=WHITE, size=12)

    # ═══════ HOJA 3: Log Completo ═══════
    ws_log = wb.create_sheet("Log")
    ws_log.sheet_properties.tabColor = TEXT_LIGHT

    ws_log.merge_cells("A1:B1")
    c = ws_log["A1"]
    c.value = "Log Completo de Sesión"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=14)
    c.fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws_log.row_dimensions[1].height = 30

    ws_log.cell(row=2, column=1, value="Línea")
    ws_log.cell(row=2, column=2, value="Contenido")
    style_header_row(ws_log, 2, 2)

    for i, line in enumerate(lines, start=3):
        ws_log.cell(row=i, column=1, value=i - 2).font = muted_font
        ws_log.cell(row=i, column=1).alignment = data_align
        ws_log.cell(row=i, column=1).border = thin_border
        safe_line = line
        if safe_line and safe_line[0] in ('=', '+', '-', '@'):
            safe_line = "'" + safe_line
        lc = ws_log.cell(row=i, column=2)
        lc.value = safe_line
        lc.data_type = 's'
        lc.number_format = '@'
        lc.font = Font(name="Consolas", color=TEXT_DARK, size=9)
        lc.alignment = left_align
        lc.border = thin_border
        if i % 2 == 0:
            ws_log.cell(row=i, column=1).fill = bg_fill
            lc.fill = bg_fill

    ws_log.column_dimensions["A"].width = 8
    ws_log.column_dimensions["B"].width = 120

    # ═══════ HOJA 4: Gráficos ═══════
    ws3 = wb.create_sheet("Gráficos")
    ws3.sheet_properties.tabColor = "2E7D32"

    CHART_W = 18
    CHART_H = 14
    CHART_ROW_SPAN = 28
    COL_1 = "C"
    COL_2 = "O"

    # Bloque 1: Severidad
    ws3.cell(row=1, column=1, value="Severidad").font = subtitle_font
    ws3.cell(row=1, column=2, value="Tickets").font = subtitle_font
    sev_data = stats.get("por_severidad", {})
    for i, (sev, cnt) in enumerate(sev_data.items(), start=2):
        ws3.cell(row=i, column=1, value=sev).font = data_font
        ws3.cell(row=i, column=2, value=cnt).font = data_font
    chart_sev_end = 1 + len(sev_data)

    # Bloque 2: Analistas
    analyst_data_chart = stats.get("por_analista", {})
    a_data_start = chart_sev_end + 2
    ws3.cell(row=a_data_start, column=1, value="Analista").font = subtitle_font
    ws3.cell(row=a_data_start, column=2, value="Tickets").font = subtitle_font
    for i, (analyst, cnt) in enumerate(analyst_data_chart.items(), start=a_data_start + 1):
        name = analyst.split("@")[0].replace(".", " ").title()
        ws3.cell(row=i, column=1, value=name).font = data_font
        ws3.cell(row=i, column=2, value=cnt).font = data_font
    a_data_end = a_data_start + len(analyst_data_chart)

    # Bloque 3: Horas
    por_hora_chart = stats.get("por_hora", {})
    h_data_start = a_data_end + 2
    h_data_end = h_data_start
    if por_hora_chart:
        ws3.cell(row=h_data_start, column=1, value="Hora").font = subtitle_font
        ws3.cell(row=h_data_start, column=2, value="Tickets").font = subtitle_font
        sorted_hours = sorted(por_hora_chart.items())
        for i, (hora, cnt) in enumerate(sorted_hours, start=h_data_start + 1):
            ws3.cell(row=i, column=1, value=f"{hora}:00").font = data_font
            ws3.cell(row=i, column=2, value=cnt).font = data_font
        h_data_end = h_data_start + len(sorted_hours)

    # Gráfico 1: Pie severidad
    if sev_data:
        pie = PieChart()
        pie.title = "Distribución por Severidad"
        pie.style = 10
        pie.width = CHART_W
        pie.height = CHART_H
        labels = Reference(ws3, min_col=1, min_row=2, max_row=chart_sev_end)
        data_ref = Reference(ws3, min_col=2, min_row=1, max_row=chart_sev_end)
        pie.add_data(data_ref, titles_from_data=True)
        pie.set_categories(labels)
        pie.dataLabels = DataLabelList()
        pie.dataLabels.showPercent = True
        pie.dataLabels.showVal = True
        pie.dataLabels.showCatName = True
        sev_list = list(sev_data.keys())
        for idx_s, sev_key in enumerate(sev_list):
            clr = SEV_COLORS.get(sev_key.upper(), PRIMARY)
            pt = DataPoint(idx=idx_s)
            pt.graphicalProperties.solidFill = clr
            pie.series[0].data_points.append(pt)
        ws3.add_chart(pie, f"{COL_1}1")

    # Gráfico 2: Bar analistas
    if analyst_data_chart:
        bar = BarChart()
        bar.type = "col"
        bar.title = "Tickets por Analista"
        bar.style = 10
        bar.width = CHART_W
        bar.height = CHART_H
        bar.y_axis.title = "Tickets"
        bar.x_axis.title = "Analista"
        data_ref = Reference(ws3, min_col=2, min_row=a_data_start,
                             max_row=a_data_end)
        cats = Reference(ws3, min_col=1, min_row=a_data_start + 1,
                         max_row=a_data_end)
        bar.add_data(data_ref, titles_from_data=True)
        bar.set_categories(cats)
        bar.shape = 4
        if bar.series:
            bar.series[0].graphicalProperties.solidFill = ACCENT
        bar.dataLabels = DataLabelList()
        bar.dataLabels.showVal = True
        ws3.add_chart(bar, f"{COL_2}1")

    # Gráfico 3: Bar horaria
    if por_hora_chart:
        bar2 = BarChart()
        bar2.type = "col"
        bar2.title = "Distribución Horaria"
        bar2.style = 10
        bar2.width = CHART_W
        bar2.height = CHART_H
        bar2.y_axis.title = "Tickets"
        bar2.x_axis.title = "Hora"
        data_ref = Reference(ws3, min_col=2, min_row=h_data_start,
                             max_row=h_data_end)
        cats = Reference(ws3, min_col=1, min_row=h_data_start + 1,
                         max_row=h_data_end)
        bar2.add_data(data_ref, titles_from_data=True)
        bar2.set_categories(cats)
        if bar2.series:
            bar2.series[0].graphicalProperties.solidFill = PRIMARY
        bar2.dataLabels = DataLabelList()
        bar2.dataLabels.showVal = True
        ws3.add_chart(bar2, f"{COL_1}{1 + CHART_ROW_SPAN}")

    ws3.column_dimensions["A"].width = 20
    ws3.column_dimensions["B"].width = 12

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    fname = os.path.basename(file_path).replace(".log", ".xlsx")
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@historico_bp.route("/api/stream/historico-live")
def sse_historico_live():
    """SSE: streaming del log de la sesión activa para el histórico."""
    def generate():
        last_size = 0
        while True:
            time.sleep(2)
            with auto_assign_lock:
                fpath = auto_assign_state.get("session_log_file")
                enabled = auto_assign_state["enabled"]
            if not enabled or not fpath:
                yield f"event: status\ndata: {json.dumps({'active': False})}\n\n"
                time.sleep(5)
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
                if len(content) != last_size:
                    last_size = len(content)
                    log_lines = [l.rstrip() for l in content.splitlines()]
                    log_stats = _parse_log_stats(log_lines)
                    yield f"event: update\ndata: {json.dumps({'active': True, 'lines': log_lines, 'stats': log_stats})}\n\n"
            except Exception:
                _logger.exception("Error leyendo log activo para SSE")

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

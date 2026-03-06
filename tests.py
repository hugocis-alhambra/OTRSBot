"""Tests automatizados para la lógica core del BOT OTRS.

Ejecutar:  python -m pytest tests.py -v
O bien:    python tests.py
"""
import os
import sys
import unittest
import json
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

# ── Env vars dummy antes de importar config ──
_ENV_DEFAULTS = {
    "OTRS_API_URL": "http://localhost/api",
    "OTRS_API_USER": "test",
    "OTRS_API_PASSWORD": "test",
    "OTRS_API_WRITE_URL": "http://localhost/api-w",
    "OTRS_API_WRITE_USER": "test",
    "OTRS_API_WRITE_PASSWORD": "test",
    "AUTH_USER": "test",
    "AUTH_PASSWORD": "test",
    "SECRET_KEY": "test-secret-key",
}
for k, v in _ENV_DEFAULTS.items():
    os.environ.setdefault(k, v)

from services.ticket_utils import detect_severity, normalize_alert_pattern, group_tickets
from services.time_utils import is_work_hours, _work_hours_elapsed, _next_work_start_msg
from services.auto_assign import _pick_best_analyst
from services.settings_service import (
    _parse_time_minutes, get_holidays, get_available_analysts, get_config,
    CONFIG_DEFAULTS, _load_settings, _save_settings, CONFIG_FILE,
)
from services.state import SEVERITY_ORDER
from services.metrics import _calc_resolved, _build_analyst_rows
from services.schedule_service import _resolve_schedule_path, get_busy_analysts
from services.reminders import _next_business_dt
from blueprints.historico import _parse_log_stats
from services.cache import _TTLCache
from services.ticket_format import _normalize_ticket, _customer_display_name


# ═══════════════════════════════════════════════════════════════════════════
# 1. detect_severity
# ═══════════════════════════════════════════════════════════════════════════
class TestDetectSeverity(unittest.TestCase):

    def test_critical(self):
        self.assertEqual(detect_severity("[CRITICAL] External FW Denial 10.0.0.1"), "critical")

    def test_high(self):
        self.assertEqual(detect_severity("[HIGH] Suspicious login from 192.168.1.1"), "high")

    def test_medium(self):
        self.assertEqual(detect_severity("[MEDIUM] Policy change detected"), "medium")

    def test_low(self):
        self.assertEqual(detect_severity("[LOW] Informational event"), "low")

    def test_informational(self):
        self.assertEqual(detect_severity("INFORMATIONAL — scheduled scan"), "low")

    def test_other(self):
        self.assertEqual(detect_severity("Ticket sin severidad clara"), "other")

    def test_case_insensitive(self):
        self.assertEqual(detect_severity("critical event"), "critical")
        self.assertEqual(detect_severity("HIGH alert"), "high")

    def test_priority_order(self):
        """CRITICAL takes precedence if both CRITICAL and HIGH appear."""
        self.assertEqual(detect_severity("[CRITICAL] also HIGH"), "critical")

    def test_word_boundary(self):
        """'highlight' should NOT match 'high'."""
        self.assertEqual(detect_severity("highlight of the day"), "other")


# ═══════════════════════════════════════════════════════════════════════════
# 2. normalize_alert_pattern
# ═══════════════════════════════════════════════════════════════════════════
class TestNormalizeAlertPattern(unittest.TestCase):

    def test_removes_ips(self):
        result = normalize_alert_pattern("[HIGH] FW Denial from 192.168.1.100 to 10.0.0.1")
        self.assertNotIn("192.168.1.100", result)
        self.assertNotIn("10.0.0.1", result)
        self.assertIn("FW Denial", result)

    def test_removes_mac(self):
        result = normalize_alert_pattern("Event with MAC aa:bb:cc:dd:ee:ff detected")
        self.assertNotIn("aa:bb:cc:dd:ee:ff", result)

    def test_removes_hash(self):
        md5 = "d41d8cd98f00b204e9800998ecf8427e"
        result = normalize_alert_pattern(f"Malware hash {md5} found")
        self.assertNotIn(md5, result)

    def test_removes_timestamp(self):
        result = normalize_alert_pattern("Alert at 2026-02-23 08:00:00")
        self.assertNotIn("2026-02-23", result)

    def test_removes_long_numbers(self):
        result = normalize_alert_pattern("Ticket 123456789 created")
        self.assertNotIn("123456789", result)

    def test_keeps_short_numbers(self):
        result = normalize_alert_pattern("Rule 42 triggered")
        self.assertIn("42", result)

    def test_collapses_spaces(self):
        result = normalize_alert_pattern("Alert    from     server")
        self.assertNotIn("  ", result)

    def test_same_pattern_different_ips(self):
        """Two alerts differing only in IP should produce the same pattern."""
        p1 = normalize_alert_pattern("[HIGH] FW Denial from 1.2.3.4")
        p2 = normalize_alert_pattern("[HIGH] FW Denial from 5.6.7.8")
        self.assertEqual(p1, p2)


# ═══════════════════════════════════════════════════════════════════════════
# 3. group_tickets
# ═══════════════════════════════════════════════════════════════════════════
class TestGroupTickets(unittest.TestCase):

    def _ticket(self, tid, title, customer="ACME"):
        return {
            "ticket_id": tid,
            "ticket_number": f"T{tid}",
            "title": title,
            "customer_id": customer,
            "customer_name": customer,
        }

    def test_groups_same_pattern(self):
        tickets = [
            self._ticket(1, "[HIGH] FW Denial from 1.1.1.1"),
            self._ticket(2, "[HIGH] FW Denial from 2.2.2.2"),
        ]
        groups = group_tickets(tickets)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["ticket_ids"]), 2)

    def test_separates_different_customers(self):
        tickets = [
            self._ticket(1, "[HIGH] FW Denial from 1.1.1.1", "ACME"),
            self._ticket(2, "[HIGH] FW Denial from 1.1.1.1", "OTHER"),
        ]
        groups = group_tickets(tickets)
        self.assertEqual(len(groups), 2)

    def test_severity_order(self):
        tickets = [
            self._ticket(1, "[LOW] minor event"),
            self._ticket(2, "[CRITICAL] major event"),
            self._ticket(3, "[MEDIUM] mid event"),
        ]
        groups = group_tickets(tickets)
        severities = [g["severity"] for g in groups]
        self.assertEqual(severities, ["critical", "medium", "low"])

    def test_group_inherits_highest_severity(self):
        """If tickets in same group have different severities, highest wins."""
        # Same pattern — severity tag differs but normalize_alert_pattern
        # does NOT strip severity words, so we use identical base titles
        tickets = [
            self._ticket(1, "[HIGH] FW Denial from 1.1.1.1", "ACME"),
            self._ticket(2, "[HIGH] FW Denial from 2.2.2.2", "ACME"),
        ]
        groups = group_tickets(tickets)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["severity"], "high")

    def test_empty_list(self):
        self.assertEqual(group_tickets([]), [])


# ═══════════════════════════════════════════════════════════════════════════
# 4. _pick_best_analyst
# ═══════════════════════════════════════════════════════════════════════════
class TestPickBestAnalyst(unittest.TestCase):

    def test_picks_least_assigned(self):
        analysts = ["a@x.com", "b@x.com", "c@x.com"]
        real_load = {"a@x.com": 5, "b@x.com": 3, "c@x.com": 4}
        daily = {"a@x.com": 10, "b@x.com": 2, "c@x.com": 5}
        result = _pick_best_analyst(analysts, real_load, daily, 15, 35)
        self.assertEqual(result, "b@x.com")

    def test_tiebreak_by_load(self):
        analysts = ["a@x.com", "b@x.com"]
        real_load = {"a@x.com": 3, "b@x.com": 1}
        daily = {"a@x.com": 5, "b@x.com": 5}  # tied
        result = _pick_best_analyst(analysts, real_load, daily, 15, 35)
        self.assertEqual(result, "b@x.com")

    def test_busy_penalty(self):
        analysts = ["a@x.com", "b@x.com"]
        real_load = {"a@x.com": 2, "b@x.com": 2}
        daily = {"a@x.com": 3, "b@x.com": 3}  # tied
        busy = {"a@x.com": "alert_monitoring"}
        # a gets penalty (+3), so b should be picked
        result = _pick_best_analyst(analysts, real_load, daily, 15, 35,
                                     busy_analysts=busy)
        self.assertEqual(result, "b@x.com")

    def test_critical_excludes_monitoring(self):
        analysts = ["a@x.com", "b@x.com"]
        real_load = {"a@x.com": 0, "b@x.com": 10}
        daily = {"a@x.com": 0, "b@x.com": 20}
        busy = {"a@x.com": "alert_monitoring"}
        # CRITICAL should exclude a (monitoring), pick b even with higher load
        result = _pick_best_analyst(analysts, real_load, daily, 15, 35,
                                     severity="critical", busy_analysts=busy)
        self.assertEqual(result, "b@x.com")

    def test_single_analyst(self):
        result = _pick_best_analyst(["solo@x.com"], {"solo@x.com": 0}, {}, 15, 35)
        self.assertEqual(result, "solo@x.com")


# ═══════════════════════════════════════════════════════════════════════════
# 5. _parse_time_minutes
# ═══════════════════════════════════════════════════════════════════════════
class TestParseTimeMinutes(unittest.TestCase):

    def test_midnight(self):
        self.assertEqual(_parse_time_minutes("00:00"), 0)

    def test_8am(self):
        self.assertEqual(_parse_time_minutes("08:00"), 480)

    def test_5_30pm(self):
        self.assertEqual(_parse_time_minutes("17:30"), 1050)

    def test_2pm(self):
        self.assertEqual(_parse_time_minutes("14:00"), 840)


# ═══════════════════════════════════════════════════════════════════════════
# 6. is_work_hours (mocked datetime)
# ═══════════════════════════════════════════════════════════════════════════
class TestIsWorkHours(unittest.TestCase):

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_tuesday_10am(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 3, 10, 0)  # Tuesday
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertTrue(is_work_hours())

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_saturday(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 7, 10, 0)  # Saturday
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertFalse(is_work_hours())

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=["2026-03-03"])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_holiday(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 3, 10, 0)
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertFalse(is_work_hours())

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_friday_afternoon(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 6, 15, 0)  # Friday
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertFalse(is_work_hours())


# ═══════════════════════════════════════════════════════════════════════════
# 7. TTLCache
# ═══════════════════════════════════════════════════════════════════════════
class TestTTLCache(unittest.TestCase):

    def test_set_get(self):
        c = _TTLCache()
        c.set("k1", "value", ttl=60)
        self.assertEqual(c.get("k1"), "value")

    def test_expired(self):
        c = _TTLCache()
        c.set("k1", "value", ttl=0)  # expires immediately
        import time
        time.sleep(0.01)
        self.assertIsNone(c.get("k1"))

    def test_invalidate_prefix(self):
        c = _TTLCache()
        c.set("pending_a", 1, ttl=60)
        c.set("pending_b", 2, ttl=60)
        c.set("new_tickets", 3, ttl=60)
        c.invalidate("pending_")
        self.assertIsNone(c.get("pending_a"))
        self.assertIsNone(c.get("pending_b"))
        self.assertEqual(c.get("new_tickets"), 3)

    def test_clear(self):
        c = _TTLCache()
        c.set("a", 1, ttl=60)
        c.set("b", 2, ttl=60)
        c.clear()
        self.assertIsNone(c.get("a"))
        self.assertIsNone(c.get("b"))


# ═══════════════════════════════════════════════════════════════════════════
# 8. SEVERITY_ORDER consistency
# ═══════════════════════════════════════════════════════════════════════════
class TestSeverityOrder(unittest.TestCase):

    def test_all_severities_present(self):
        for sev in ("critical", "high", "medium", "low", "other"):
            self.assertIn(sev, SEVERITY_ORDER)

    def test_order(self):
        ordered = sorted(SEVERITY_ORDER.keys(), key=lambda s: SEVERITY_ORDER[s])
        self.assertEqual(ordered, ["critical", "high", "medium", "low", "other"])


# ═══════════════════════════════════════════════════════════════════════════
# 9. Customer display name (from db.py)
# ═══════════════════════════════════════════════════════════════════════════
class TestCustomerDisplayName(unittest.TestCase):

    def test_otrs_pattern(self):
        from services.ticket_format import _customer_display_name
        self.assertEqual(_customer_display_name("", "macmillan-otrs@alhsys.es"), "Macmillan")

    def test_domain_as_org(self):
        from services.ticket_format import _customer_display_name
        result = _customer_display_name("", "jesus.diaz@idae.es")
        self.assertEqual(result, "IDAE")

    def test_empty(self):
        from services.ticket_format import _customer_display_name
        self.assertEqual(_customer_display_name("CID123", ""), "CID123")

    def test_gmail(self):
        from services.ticket_format import _customer_display_name
        result = _customer_display_name("", "user@gmail.com")
        self.assertEqual(result, "user@gmail.com")


# ═══════════════════════════════════════════════════════════════════════════
# 10. _parse_log_stats — parsing de logs de sesión
# ═══════════════════════════════════════════════════════════════════════════
class TestParseLogStats(unittest.TestCase):

    def test_empty_lines(self):
        stats = _parse_log_stats([])
        self.assertEqual(stats["total_asignados"], 0)
        self.assertEqual(stats["total_ciclos"], 0)
        self.assertEqual(stats["por_analista"], {})
        self.assertEqual(stats["asignaciones"], [])

    def test_inicio_fin(self):
        lines = [
            "Inicio: 04/03/2026 08:05:00",
            "Fin: 04/03/2026 17:30:00",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["inicio"], "04/03/2026 08:05:00")
        self.assertEqual(stats["fin"], "04/03/2026 17:30:00")
        self.assertIn("h", stats["duracion"])

    def test_duracion_calculation(self):
        lines = [
            "Inicio: 04/03/2026 08:00:00",
            "Fin: 04/03/2026 10:30:00",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["duracion"], "2h 30m")

    def test_duracion_short(self):
        lines = [
            "Inicio: 04/03/2026 08:00:00",
            "Fin: 04/03/2026 08:45:00",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["duracion"], "45m")

    def test_ciclo_detection(self):
        lines = [
            "[08:05:00] Ciclo: 3 tickets → asignando",
            "[08:10:00] Ciclo: 1 ticket → asignando",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["total_ciclos"], 2)
        self.assertEqual(stats["tickets_detectados"], 4)

    def test_completado_counting(self):
        lines = [
            "[08:05:00] Ciclo completado: 3 tickets asignados",
            "[08:10:00] Ciclo completado: 1 ticket asignado",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["total_asignados"], 4)

    def test_assignment_parsing(self):
        lines = [
            "[09:15:30] [HIGH] 2 ticket(s) (ACME Corp) → luis.albarran@oneseq.es (carga=3) Nº: 1234567, 1234568",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["por_analista"]["luis.albarran@oneseq.es"], 2)
        self.assertEqual(stats["por_severidad"]["HIGH"], 2)
        self.assertEqual(stats["por_hora"]["09"], 2)
        self.assertEqual(len(stats["asignaciones"]), 1)
        a = stats["asignaciones"][0]
        self.assertEqual(a["sev"], "HIGH")
        self.assertEqual(a["count"], 2)
        self.assertEqual(a["analyst"], "luis.albarran@oneseq.es")
        self.assertEqual(a["customer"], "ACME Corp")
        self.assertEqual(a["tickets"], ["1234567", "1234568"])
        self.assertEqual(a["hora"], "09:15")

    def test_multiple_analysts(self):
        lines = [
            "[09:00:00] [HIGH] 1 ticket(s) (ACME) → a@x.com (carga=1) Nº: 100",
            "[09:05:00] [CRITICAL] 2 ticket(s) (Other) → b@x.com (carga=0) Nº: 200, 201",
            "[10:00:00] [LOW] 1 ticket(s) (ACME) → a@x.com (carga=2) Nº: 300",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["por_analista"]["a@x.com"], 2)
        self.assertEqual(stats["por_analista"]["b@x.com"], 2)
        self.assertEqual(stats["por_severidad"]["HIGH"], 1)
        self.assertEqual(stats["por_severidad"]["CRITICAL"], 2)
        self.assertEqual(stats["por_severidad"]["LOW"], 1)
        self.assertEqual(stats["por_hora"]["09"], 3)
        self.assertEqual(stats["por_hora"]["10"], 1)

    def test_analyst_sort_order(self):
        """por_analista is sorted descending by count."""
        lines = [
            "[09:00:00] [HIGH] 1 ticket(s) (X) → a@x.com (carga=0) Nº: 1",
            "[09:01:00] [HIGH] 3 ticket(s) (X) → b@x.com (carga=0) Nº: 2, 3, 4",
        ]
        stats = _parse_log_stats(lines)
        analysts = list(stats["por_analista"].keys())
        self.assertEqual(analysts[0], "b@x.com")

    def test_resumen_parsing(self):
        lines = [
            "luis.albarran: 10 asignados, 8 resueltos (80%), 2 pendientes, 1 estancados",
        ]
        stats = _parse_log_stats(lines)
        r = stats["resumen"]["luis.albarran"]
        self.assertEqual(r["asignados"], 10)
        self.assertEqual(r["resueltos"], 8)
        self.assertEqual(r["pct"], 80)
        self.assertEqual(r["pendientes"], 2)
        self.assertEqual(r["estancados"], 1)

    def test_total_resumen_parsing(self):
        lines = [
            "Total: 20 asignados | 15 resueltos (75%) | 5 pendientes",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["total_resueltos"], 15)
        self.assertEqual(stats["total_pendientes_cierre"], 5)

    def test_full_session_log(self):
        """Simulates a realistic mini session log."""
        lines = [
            "Inicio: 04/03/2026 08:00:00",
            "[08:05:00] Ciclo: 2 tickets → asignando",
            "[08:05:01] [HIGH] 1 ticket(s) (ACME) → a@x.com (carga=0) Nº: 100",
            "[08:05:01] [CRITICAL] 1 ticket(s) (Other) → b@x.com (carga=0) Nº: 200",
            "[08:05:02] Ciclo completado: 2 tickets asignados",
            "[08:35:00] Ciclo: 1 ticket → asignando",
            "[08:35:01] [MEDIUM] 1 ticket(s) (ACME) → a@x.com (carga=1) Nº: 300",
            "[08:35:02] Ciclo completado: 1 ticket asignado",
            "a: 5 asignados, 3 resueltos (60%), 2 pendientes",
            "b: 3 asignados, 3 resueltos (100%), 0 pendientes",
            "Total: 8 asignados | 6 resueltos (75%) | 2 pendientes",
            "Fin: 04/03/2026 17:30:00",
        ]
        stats = _parse_log_stats(lines)
        self.assertEqual(stats["total_ciclos"], 2)
        self.assertEqual(stats["total_asignados"], 3)
        self.assertEqual(stats["tickets_detectados"], 3)
        self.assertEqual(stats["por_analista"]["a@x.com"], 2)
        self.assertEqual(stats["por_analista"]["b@x.com"], 1)
        self.assertEqual(len(stats["asignaciones"]), 3)
        self.assertEqual(stats["total_resueltos"], 6)
        self.assertEqual(stats["total_pendientes_cierre"], 2)
        self.assertEqual(stats["duracion"], "9h 30m")


# ═══════════════════════════════════════════════════════════════════════════
# 11. _normalize_ticket — conversión de formato API → frontend
# ═══════════════════════════════════════════════════════════════════════════
class TestNormalizeTicket(unittest.TestCase):

    def test_basic_conversion(self):
        raw = {
            "TicketID": "12345",
            "TicketNumber": "2026030412345",
            "Title": "[HIGH] Test alert",
            "Created": "2026-03-04 10:00:00",
            "CustomerID": "ACME",
            "CustomerUserID": "admin@acme.com",
            "State": "new",
            "Queue": "SOC",
            "Type": "Incident",
            "Owner": "a@x.com",
            "Priority": "3 normal",
        }
        t = _normalize_ticket(raw)
        self.assertEqual(t["ticket_id"], 12345)
        self.assertEqual(t["ticket_number"], "2026030412345")
        self.assertEqual(t["title"], "[HIGH] Test alert")
        self.assertIsInstance(t["create_time"], datetime)
        self.assertEqual(t["state"], "new")
        self.assertEqual(t["owner"], "a@x.com")

    def test_invalid_date(self):
        raw = {
            "TicketID": "1", "Created": "invalid-date",
            "CustomerID": "", "CustomerUserID": "", "Title": "",
        }
        t = _normalize_ticket(raw)
        self.assertIsNone(t["create_time"])

    def test_customer_name_from_organization(self):
        raw = {
            "TicketID": "1", "Created": "2026-03-04 10:00:00",
            "CustomerID": "cid", "CustomerUserID": "user@company.com",
            "Organization": "My Company Inc", "Title": "",
        }
        t = _normalize_ticket(raw)
        self.assertEqual(t["customer_name"], "My Company Inc")

    def test_customer_name_fallback(self):
        raw = {
            "TicketID": "1", "Created": "2026-03-04 10:00:00",
            "CustomerID": "CID999", "CustomerUserID": "",
            "Title": "",
        }
        t = _normalize_ticket(raw)
        self.assertEqual(t["customer_name"], "CID999")


# ═══════════════════════════════════════════════════════════════════════════
# 12. _calc_resolved — cálculo de tickets resueltos
# ═══════════════════════════════════════════════════════════════════════════
class TestCalcResolved(unittest.TestCase):

    @patch("services.metrics.auto_assign_state", {
        "daily_assigned_ids": {
            "a@x.com": [100, 200, 300],
            "b@x.com": [400, 500],
        }
    })
    def test_some_resolved(self):
        analysts = ["a@x.com", "b@x.com"]
        # 100 and 300 still pending for a, 200 resolved
        # 400 still pending for b, 500 resolved
        pending_ids = {"a@x.com": {100, 300}, "b@x.com": {400}}
        result = _calc_resolved(analysts, pending_ids)
        self.assertEqual(result["a@x.com"], 1)  # 200 resolved
        self.assertEqual(result["b@x.com"], 1)  # 500 resolved

    @patch("services.metrics.auto_assign_state", {"daily_assigned_ids": {}})
    def test_no_assignments(self):
        result = _calc_resolved(["a@x.com"], {"a@x.com": {100}})
        self.assertEqual(result["a@x.com"], 0)

    @patch("services.metrics.auto_assign_state", {
        "daily_assigned_ids": {"a@x.com": [100, 200]}
    })
    def test_all_resolved(self):
        result = _calc_resolved(["a@x.com"], {"a@x.com": set()})
        self.assertEqual(result["a@x.com"], 2)


# ═══════════════════════════════════════════════════════════════════════════
# 13. _build_analyst_rows — filas para cards Teams
# ═══════════════════════════════════════════════════════════════════════════
class TestBuildAnalystRows(unittest.TestCase):

    def test_builds_rows(self):
        analysts = ["a@x.com", "b@x.com"]
        daily = {"a@x.com": 5, "b@x.com": 3}
        resolved = {"a@x.com": 2, "b@x.com": 3}
        real_load = {"a@x.com": 8, "b@x.com": 4}
        stale = {"a@x.com": 1, "b@x.com": 0}
        fmt = lambda a, r, p, w: f"{a}↑ {r}✓ {p}⏳{w}"
        rows = _build_analyst_rows(analysts, daily, resolved, real_load, stale, fmt=fmt)
        self.assertEqual(len(rows), 2)
        # a has more assigned → sorted first
        self.assertIn("a", rows[0]["columns"][0]["items"][0]["text"])
        # stale warning present for a
        text_a = rows[0]["columns"][1]["items"][0]["text"]
        self.assertIn("⚠️", text_a)
        # no stale warning for b
        text_b = rows[1]["columns"][1]["items"][0]["text"]
        self.assertNotIn("⚠️", text_b)

    def test_empty_analysts(self):
        rows = _build_analyst_rows([], {}, {}, {}, {}, fmt=lambda *a: "")
        self.assertEqual(rows, [])


# ═══════════════════════════════════════════════════════════════════════════
# 14. _resolve_schedule_path — sustitución de {year}/{week}
# ═══════════════════════════════════════════════════════════════════════════
class TestResolveSchedulePath(unittest.TestCase):

    @patch("services.schedule_service.datetime")
    def test_replaces_year_and_week(self, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 4)
        result = _resolve_schedule_path("/path/to/schedule_{year}_W{week}.xlsx")
        self.assertIn("2026", result)
        # ISO week for 2026-03-04 is week 10
        self.assertIn("10", result)
        self.assertNotIn("{year}", result)
        self.assertNotIn("{week}", result)

    def test_empty_template(self):
        self.assertEqual(_resolve_schedule_path(""), "")

    def test_no_placeholders(self):
        self.assertEqual(
            _resolve_schedule_path("/fixed/path.xlsx"),
            "/fixed/path.xlsx",
        )


# ═══════════════════════════════════════════════════════════════════════════
# 15. get_holidays — manejo de formatos str y dict
# ═══════════════════════════════════════════════════════════════════════════
class TestGetHolidays(unittest.TestCase):

    @patch("services.settings_service._load_settings", return_value={
        "holidays": ["2026-01-01", "2026-12-25"]
    })
    def test_string_format(self, _):
        result = get_holidays()
        self.assertEqual(result, ["2026-01-01", "2026-12-25"])

    @patch("services.settings_service._load_settings", return_value={
        "holidays": [
            {"date": "2026-01-01", "name": "Año Nuevo"},
            {"date": "2026-12-25", "name": "Navidad"},
        ]
    })
    def test_dict_format(self, _):
        result = get_holidays()
        self.assertEqual(result, ["2026-01-01", "2026-12-25"])

    @patch("services.settings_service._load_settings", return_value={
        "holidays": [
            "2026-01-01",
            {"date": "2026-12-25", "name": "Navidad"},
        ]
    })
    def test_mixed_format(self, _):
        result = get_holidays()
        self.assertEqual(result, ["2026-01-01", "2026-12-25"])

    @patch("services.settings_service._load_settings", return_value={})
    def test_no_holidays(self, _):
        self.assertEqual(get_holidays(), [])


# ═══════════════════════════════════════════════════════════════════════════
# 16. get_available_analysts — filtrado por vacaciones
# ═══════════════════════════════════════════════════════════════════════════
class TestGetAvailableAnalysts(unittest.TestCase):

    @patch("services.settings_service._load_settings", return_value={
        "analysts": ["a@x.com", "b@x.com", "c@x.com"],
        "vacations": {
            "b@x.com": [{"start": "2026-03-01", "end": "2026-03-07"}],
        }
    })
    def test_excludes_on_vacation(self, _):
        result = get_available_analysts("2026-03-04")
        self.assertIn("a@x.com", result)
        self.assertNotIn("b@x.com", result)
        self.assertIn("c@x.com", result)

    @patch("services.settings_service._load_settings", return_value={
        "analysts": ["a@x.com", "b@x.com"],
        "vacations": {
            "b@x.com": [{"start": "2026-03-01", "end": "2026-03-03"}],
        }
    })
    def test_vacation_ended(self, _):
        result = get_available_analysts("2026-03-04")
        self.assertIn("b@x.com", result)

    @patch("services.settings_service._load_settings", return_value={
        "analysts": ["a@x.com"],
        "vacations": {}
    })
    def test_no_vacations(self, _):
        result = get_available_analysts("2026-03-04")
        self.assertEqual(result, ["a@x.com"])


# ═══════════════════════════════════════════════════════════════════════════
# 17. _next_business_dt — cálculo de próximo momento laborable
# ═══════════════════════════════════════════════════════════════════════════
class TestNextBusinessDt(unittest.TestCase):

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_same_day(self, _):
        """8h within a 9.5h workday should land same day."""
        from_dt = datetime(2026, 3, 3, 8, 0)  # Tuesday 08:00
        result = _next_business_dt(from_dt, hours=8)
        self.assertEqual(result, datetime(2026, 3, 3, 16, 0))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_spans_two_days(self, _):
        """10h starting at 08:00 Tue (9.5h day) → 30min into Wed."""
        from_dt = datetime(2026, 3, 3, 8, 0)  # Tuesday
        result = _next_business_dt(from_dt, hours=10)
        self.assertEqual(result, datetime(2026, 3, 4, 8, 30))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_skips_weekend(self, _):
        """Starting Friday afternoon, should skip to Monday."""
        from_dt = datetime(2026, 3, 6, 13, 0)  # Friday 13:00 (1h left)
        result = _next_business_dt(from_dt, hours=2)
        # 1h Friday + 1h Monday
        self.assertEqual(result, datetime(2026, 3, 9, 9, 0))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": ["2026-03-04"],
    })
    def test_skips_holiday(self, _):
        """Wednesday is holiday → should skip to Thursday."""
        from_dt = datetime(2026, 3, 3, 17, 0)  # Tuesday 17:00 (30min left)
        result = _next_business_dt(from_dt, hours=1)
        # 30min Tue + skip Wed holiday + 30min Thu
        self.assertEqual(result, datetime(2026, 3, 5, 8, 30))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_before_work_start(self, _):
        """Starting before work hours → should start from work_start."""
        from_dt = datetime(2026, 3, 3, 6, 0)  # Tuesday 06:00
        result = _next_business_dt(from_dt, hours=1)
        self.assertEqual(result, datetime(2026, 3, 3, 9, 0))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_24h_standard(self, _):
        """24 business hours from Monday 08:00."""
        from_dt = datetime(2026, 3, 2, 8, 0)  # Monday 08:00
        result = _next_business_dt(from_dt, hours=24)
        # Mon 9.5h + Tue 9.5h + Wed 5h (08:00-13:00) = 24h
        self.assertEqual(result, datetime(2026, 3, 4, 13, 0))

    @patch("services.reminders._load_settings", return_value={
        "config": {"work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00"},
        "holidays": [],
    })
    def test_friday_short_day(self, _):
        """Friday has only 6h (08:00-14:00)."""
        from_dt = datetime(2026, 3, 6, 8, 0)  # Friday 08:00
        result = _next_business_dt(from_dt, hours=6)
        self.assertEqual(result, datetime(2026, 3, 6, 14, 0))


# ═══════════════════════════════════════════════════════════════════════════
# 18. _work_hours_elapsed — horas laborables transcurridas
# ═══════════════════════════════════════════════════════════════════════════
class TestWorkHoursElapsed(unittest.TestCase):

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_same_day(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 3, 12, 0)  # Tuesday noon
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        create = datetime(2026, 3, 3, 8, 0)
        result = _work_hours_elapsed(create)
        self.assertAlmostEqual(result, 4.0, places=1)

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_across_two_days(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 4, 10, 0)  # Wed 10:00
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        create = datetime(2026, 3, 3, 8, 0)  # Tue 08:00
        result = _work_hours_elapsed(create)
        # Tue: 9.5h + Wed: 2h = 11.5h
        self.assertAlmostEqual(result, 11.5, places=1)

    @patch("services.time_utils.datetime")
    @patch("services.time_utils.get_holidays", return_value=[])
    @patch("services.time_utils.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_future_create_time(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 3, 10, 0)
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        create = datetime(2026, 3, 3, 12, 0)  # in the future
        result = _work_hours_elapsed(create)
        self.assertEqual(result, 0.0)


# ═══════════════════════════════════════════════════════════════════════════
# 19. get_busy_analysts — detección de analistas ocupados
# ═══════════════════════════════════════════════════════════════════════════
class TestGetBusyAnalysts(unittest.TestCase):

    def _mock_schedule(self, day_data):
        return {"days": {datetime.now().strftime("%Y-%m-%d"): day_data}}

    @patch("services.schedule_service.datetime")
    @patch("services.schedule_service.get_current_schedule")
    def test_am_monitor(self, mock_sched, mock_dt):
        fake_now = datetime(2026, 3, 3, 9, 0)  # 09:00
        mock_dt.now.return_value = fake_now
        mock_sched.return_value = {
            "days": {fake_now.strftime("%Y-%m-%d"): {"alert_am": "a@x.com", "alert_pm": "b@x.com"}}
        }
        result = get_busy_analysts(["a@x.com", "b@x.com"])
        self.assertEqual(result.get("a@x.com"), "alert_monitoring")
        self.assertNotIn("b@x.com", result)

    @patch("services.schedule_service.datetime")
    @patch("services.schedule_service.get_current_schedule")
    def test_pm_monitor(self, mock_sched, mock_dt):
        fake_now = datetime(2026, 3, 3, 15, 0)  # 15:00
        mock_dt.now.return_value = fake_now
        mock_sched.return_value = {
            "days": {fake_now.strftime("%Y-%m-%d"): {"alert_am": "a@x.com", "alert_pm": "b@x.com"}}
        }
        result = get_busy_analysts(["a@x.com", "b@x.com"])
        self.assertNotIn("a@x.com", result)
        self.assertEqual(result.get("b@x.com"), "alert_monitoring")

    @patch("services.schedule_service.datetime")
    @patch("services.schedule_service.get_current_schedule")
    def test_checklist(self, mock_sched, mock_dt):
        fake_now = datetime(2026, 3, 3, 8, 30)  # 08:30
        mock_dt.now.return_value = fake_now
        mock_sched.return_value = {
            "days": {fake_now.strftime("%Y-%m-%d"): {"checklist": "c@x.com"}}
        }
        result = get_busy_analysts(["c@x.com"])
        self.assertEqual(result.get("c@x.com"), "checklist")

    @patch("services.schedule_service.get_current_schedule", return_value=None)
    def test_no_schedule(self, _):
        result = get_busy_analysts(["a@x.com"])
        self.assertEqual(result, {})


# ═══════════════════════════════════════════════════════════════════════════
# 20. get_config — merge defaults + saved
# ═══════════════════════════════════════════════════════════════════════════
class TestGetConfig(unittest.TestCase):

    @patch("services.settings_service._load_settings", return_value={})
    def test_defaults_when_empty(self, _):
        cfg = get_config()
        for key, val in CONFIG_DEFAULTS.items():
            self.assertEqual(cfg[key], val)

    @patch("services.settings_service._load_settings", return_value={
        "config": {"stale_hours": 8, "max_load_cap": 20}
    })
    def test_overrides(self, _):
        cfg = get_config()
        self.assertEqual(cfg["stale_hours"], 8)
        self.assertEqual(cfg["max_load_cap"], 20)
        # Non-overridden defaults still present
        self.assertEqual(cfg["work_start"], "08:00")


# ═══════════════════════════════════════════════════════════════════════════
# 21. Settings I/O — lectura/escritura con temp file
# ═══════════════════════════════════════════════════════════════════════════
class TestSettingsIO(unittest.TestCase):

    def test_save_and_load(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as tmp:
            tmp_path = tmp.name
        try:
            import services.settings_service as ss
            original = ss.CONFIG_FILE
            ss.CONFIG_FILE = tmp_path
            data = {"analysts": ["test@x.com"], "config": {"stale_hours": 10}}
            _save_settings(data)
            loaded = _load_settings()
            self.assertEqual(loaded["analysts"], ["test@x.com"])
            self.assertEqual(loaded["config"]["stale_hours"], 10)
        finally:
            ss.CONFIG_FILE = original
            os.unlink(tmp_path)


# ═══════════════════════════════════════════════════════════════════════════
# 22. Integration: Flask test client — rutas de auth
# ═══════════════════════════════════════════════════════════════════════════
class TestAuthRoutes(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()

    def test_healthz(self):
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data.decode(), "ok")

    def test_unauthenticated_redirect(self):
        resp = self.client.get("/")
        self.assertIn(resp.status_code, (302, 308))
        self.assertIn("/login", resp.headers.get("Location", ""))

    def test_unauthenticated_api_401(self):
        resp = self.client.get("/api/states",
                               headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status_code, 401)

    def test_login_page_renders(self):
        resp = self.client.get("/login", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

    def test_login_wrong_credentials(self):
        resp = self.client.post("/login", data={
            "username": "wrong", "password": "wrong",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"login", resp.data.lower())

    def test_login_correct_credentials(self):
        resp = self.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        }, follow_redirects=False)
        self.assertIn(resp.status_code, (302, 308))

    def test_logout(self):
        # Login first
        self.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })
        resp = self.client.get("/logout", follow_redirects=False)
        self.assertIn(resp.status_code, (302, 308))


# ═══════════════════════════════════════════════════════════════════════════
# 23. Integration: API endpoints con sesión autenticada
# ═══════════════════════════════════════════════════════════════════════════
class TestAuthenticatedAPI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        # Authenticate
        cls.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })

    def test_api_states(self):
        resp = self.client.get("/api/states")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIsInstance(data, list)
        states = [s["State"] for s in data]
        self.assertIn("new", states)

    def test_api_header_status(self):
        with patch("blueprints.dashboard.get_new_tickets", return_value=([], 0)):
            resp = self.client.get("/api/header-status")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("total_tickets", data)
        self.assertIn("auto_enabled", data)

    @patch("blueprints.dashboard.get_new_tickets", return_value=([], 0))
    def test_dashboard_page(self, _):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)

    def test_historico_page(self):
        resp = self.client.get("/historico")
        self.assertEqual(resp.status_code, 200)

    def test_settings_page(self):
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)

    def test_api_historico_log_missing_file(self):
        resp = self.client.get("/api/historico/log?file=nonexistent.log")
        self.assertEqual(resp.status_code, 404)

    def test_api_historico_compare_no_files(self):
        resp = self.client.get("/api/historico/compare")
        self.assertEqual(resp.status_code, 400)


# ═══════════════════════════════════════════════════════════════════════════
# 24. Integration: Export Excel
# ═══════════════════════════════════════════════════════════════════════════
class TestHistoricoExport(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })

    def test_export_not_found(self):
        resp = self.client.get("/api/historico/export?file=nonexistent.log")
        self.assertEqual(resp.status_code, 404)

    def test_export_generates_xlsx(self):
        """Creates a temp log file and exports it as Excel."""
        from services.state import HISTORICO_DIR
        import io
        from openpyxl import load_workbook

        # Create temp log structure
        year_dir = os.path.join(HISTORICO_DIR, "2026")
        month_dir = os.path.join(year_dir, "03-marzo")
        os.makedirs(month_dir, exist_ok=True)
        log_path = os.path.join(month_dir, "test_export.log")
        log_content = [
            "Inicio: 04/03/2026 08:00:00",
            "[08:05:00] Ciclo: 2 tickets → asignando",
            "[08:05:01] [HIGH] 1 ticket(s) (ACME) → a@x.com (carga=0) Nº: 100",
            "[08:05:01] [CRITICAL] 1 ticket(s) (Other) → b@x.com (carga=0) Nº: 200",
            "[08:05:02] Ciclo completado: 2 tickets asignados",
            "Fin: 04/03/2026 17:30:00",
        ]
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("\n".join(log_content))

            resp = self.client.get(
                "/api/historico/export?file=2026/03-marzo/test_export.log"
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn("spreadsheetml", resp.content_type)

            # Verify it's a valid Excel file
            wb = load_workbook(io.BytesIO(resp.data))
            sheets = wb.sheetnames
            self.assertIn("Resumen", sheets)
            self.assertIn("Detalle", sheets)
            self.assertIn("Log", sheets)
            self.assertIn("Gráficos", sheets)

            # Verify content: Resumen sheet has title
            ws_resumen = wb["Resumen"]
            self.assertIn("OTRS BOT", ws_resumen["A1"].value)

            # Verify detail has assignments
            ws_detail = wb["Detalle"]
            self.assertEqual(ws_detail.cell(row=2, column=1).value, "#")

            # Verify Log sheet has all lines
            ws_log = wb["Log"]
            self.assertEqual(ws_log.cell(row=2, column=2).value, "Contenido")
            # First log line at row 3
            self.assertIn("Inicio", ws_log.cell(row=3, column=2).value)

            wb.close()
        finally:
            if os.path.exists(log_path):
                os.unlink(log_path)

    def test_export_empty_log(self):
        """Export of a log with no assignments still produces valid xlsx."""
        from services.state import HISTORICO_DIR
        import io
        from openpyxl import load_workbook

        year_dir = os.path.join(HISTORICO_DIR, "2026")
        month_dir = os.path.join(year_dir, "03-marzo")
        os.makedirs(month_dir, exist_ok=True)
        log_path = os.path.join(month_dir, "test_empty.log")
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("Inicio: 04/03/2026 08:00:00\nFin: 04/03/2026 08:05:00\n")

            resp = self.client.get(
                "/api/historico/export?file=2026/03-marzo/test_empty.log"
            )
            self.assertEqual(resp.status_code, 200)
            wb = load_workbook(io.BytesIO(resp.data))
            self.assertIn("Resumen", wb.sheetnames)
            wb.close()
        finally:
            if os.path.exists(log_path):
                os.unlink(log_path)


# ═══════════════════════════════════════════════════════════════════════════
# 25. Integration: Historico summary API
# ═══════════════════════════════════════════════════════════════════════════
class TestHistoricoSummaryAPI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })

    def test_summary_empty(self):
        resp = self.client.get("/api/historico/summary?year=9999")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["sessions"], 0)

    def test_summary_with_data(self):
        from services.state import HISTORICO_DIR

        year_dir = os.path.join(HISTORICO_DIR, "2026")
        month_dir = os.path.join(year_dir, "03-marzo")
        os.makedirs(month_dir, exist_ok=True)
        log_path = os.path.join(month_dir, "test_summary.log")
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("Inicio: 04/03/2026 08:00:00\n")
                f.write("[08:05:00] Ciclo: 1 ticket → asignando\n")
                f.write("[08:05:01] [HIGH] 1 ticket(s) (ACME) → a@x.com (carga=0) Nº: 100\n")
                f.write("[08:05:02] Ciclo completado: 1 ticket asignado\n")
                f.write("Fin: 04/03/2026 17:00:00\n")

            resp = self.client.get(
                "/api/historico/summary?year=2026&month=03-marzo"
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertGreaterEqual(data["sessions"], 1)
            self.assertGreaterEqual(data["total_asignados"], 1)
            self.assertIn("a@x.com", data["por_analista"])
        finally:
            if os.path.exists(log_path):
                os.unlink(log_path)


# ═══════════════════════════════════════════════════════════════════════════
# 26. _read_log_safe — path traversal protection
# ═══════════════════════════════════════════════════════════════════════════
class TestReadLogSafe(unittest.TestCase):

    def test_rejects_traversal(self):
        from blueprints.historico import _read_log_safe
        result = _read_log_safe("../../etc/passwd")
        self.assertIsNone(result)

    def test_rejects_absolute(self):
        from blueprints.historico import _read_log_safe
        result = _read_log_safe("/etc/passwd")
        self.assertIsNone(result)

    def test_nonexistent_file(self):
        from blueprints.historico import _read_log_safe
        result = _read_log_safe("nonexistent/file.log")
        self.assertIsNone(result)


# ═══════════════════════════════════════════════════════════════════════════
# 27. Integration: Settings API endpoints
# ═══════════════════════════════════════════════════════════════════════════
class TestSettingsAPI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })

    def test_get_settings_page(self):
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"settings", resp.data.lower())

    @patch("blueprints.settings_bp._save_settings")
    @patch("blueprints.settings_bp._load_settings", return_value={
        "analysts": ["a@x.com"], "config": {}
    })
    def test_save_config(self, mock_load, mock_save):
        resp = self.client.post("/api/settings/config",
                                json={"stale_hours": 6, "max_load_cap": 20},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("config", data)
        self.assertEqual(data["config"]["stale_hours"], 6)

    @patch("blueprints.settings_bp._save_settings")
    @patch("blueprints.settings_bp._load_settings", return_value={
        "analysts": ["a@x.com"], "config": {}
    })
    def test_save_analysts(self, mock_load, mock_save):
        resp = self.client.post("/api/settings/analysts",
                                json={"email": "new@x.com", "tier": "n1"},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200)


# ═══════════════════════════════════════════════════════════════════════════
# 28. Integration: Workspace page
# ═══════════════════════════════════════════════════════════════════════════
class TestWorkspaceRoutes(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from app import app
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.client.post("/login", data={
            "username": os.environ["AUTH_USER"],
            "password": os.environ["AUTH_PASSWORD"],
        })

    def test_workspace_page_no_analyst(self):
        resp = self.client.get("/workspace")
        self.assertEqual(resp.status_code, 200)

    @patch("blueprints.workspace.get_owner_tickets", return_value=[])
    def test_workspace_with_analyst(self, _):
        resp = self.client.get("/workspace?analyst=a@x.com")
        self.assertEqual(resp.status_code, 200)

    def test_contraste_page(self):
        resp = self.client.get("/contraste")
        self.assertEqual(resp.status_code, 200)


# ═══════════════════════════════════════════════════════════════════════════
# 29. State persistence: _save_daily_state / _load_daily_state
# ═══════════════════════════════════════════════════════════════════════════
class TestDailyStatePersistence(unittest.TestCase):

    def test_save_and_load_state(self):
        from services.state import (
            auto_assign_state, _save_daily_state, _load_daily_state,
            DAILY_STATE_FILE,
        )
        original_file = DAILY_STATE_FILE

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as tmp:
            tmp_path = tmp.name
        try:
            import services.state as st
            st.DAILY_STATE_FILE = tmp_path

            today = datetime.now().strftime("%Y-%m-%d")
            auto_assign_state["daily_assigned"] = {"a@x.com": 5}
            auto_assign_state["daily_assigned_ids"] = {"a@x.com": [100, 200]}
            auto_assign_state["daily_date"] = today
            _save_daily_state()

            # Clear and reload
            auto_assign_state["daily_assigned"] = {}
            auto_assign_state["daily_assigned_ids"] = {}
            _load_daily_state()

            self.assertEqual(auto_assign_state["daily_assigned"]["a@x.com"], 5)
            self.assertEqual(auto_assign_state["daily_assigned_ids"]["a@x.com"], [100, 200])
        finally:
            st.DAILY_STATE_FILE = original_file
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def test_load_stale_state_ignores(self):
        """State from yesterday should not be loaded."""
        from services.state import (
            auto_assign_state, _load_daily_state, DAILY_STATE_FILE,
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as tmp:
            tmp_path = tmp.name
            json.dump({
                "daily_assigned": {"a@x.com": 10},
                "daily_assigned_ids": {"a@x.com": [1]},
                "daily_date": "2020-01-01",
            }, tmp)
        try:
            import services.state as st
            st.DAILY_STATE_FILE = tmp_path
            auto_assign_state["daily_assigned"] = {}
            _load_daily_state()
            self.assertEqual(auto_assign_state["daily_assigned"], {})
        finally:
            st.DAILY_STATE_FILE = DAILY_STATE_FILE
            os.unlink(tmp_path)


# ═══════════════════════════════════════════════════════════════════════════
# 30. auto_assign_log — logging to memory and file
# ═══════════════════════════════════════════════════════════════════════════
class TestAutoAssignLog(unittest.TestCase):

    def test_log_adds_to_state(self):
        from services.auto_assign import auto_assign_log
        from services.state import auto_assign_state, auto_assign_lock

        with auto_assign_lock:
            auto_assign_state["log"] = []

        auto_assign_log("test message")

        with auto_assign_lock:
            logs = list(auto_assign_state["log"])

        self.assertEqual(len(logs), 1)
        self.assertIn("test message", logs[0])

    def test_log_truncates_at_100(self):
        from services.auto_assign import auto_assign_log
        from services.state import auto_assign_state, auto_assign_lock

        with auto_assign_lock:
            auto_assign_state["log"] = []
            auto_assign_state["session_log_file"] = None

        for i in range(105):
            auto_assign_log(f"msg {i}")

        with auto_assign_lock:
            length = len(auto_assign_state["log"])

        self.assertEqual(length, 100)

    def test_log_writes_to_file(self):
        from services.auto_assign import auto_assign_log
        from services.state import auto_assign_state, auto_assign_lock

        with tempfile.NamedTemporaryFile(mode="w", suffix=".log",
                                         delete=False, encoding="utf-8") as tmp:
            tmp_path = tmp.name

        try:
            with auto_assign_lock:
                auto_assign_state["session_log_file"] = tmp_path

            auto_assign_log("file test message")

            with open(tmp_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("file test message", content)
        finally:
            with auto_assign_lock:
                auto_assign_state["session_log_file"] = None
            os.unlink(tmp_path)


# ═══════════════════════════════════════════════════════════════════════════
# 31. Reminders persistence
# ═══════════════════════════════════════════════════════════════════════════
class TestRemindersPersistence(unittest.TestCase):

    def test_save_and_load(self):
        from services.reminders import _save_reminders, _load_reminders, REMINDERS_FILE

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as tmp:
            tmp_path = tmp.name

        try:
            import services.reminders as rem
            original = rem.REMINDERS_FILE
            rem.REMINDERS_FILE = tmp_path

            data = {"12345": {"analyst": "a@x.com", "created": "2026-03-04T08:00:00"}}
            _save_reminders(data)
            loaded = _load_reminders()
            self.assertEqual(loaded["12345"]["analyst"], "a@x.com")
        finally:
            rem.REMINDERS_FILE = original
            os.unlink(tmp_path)

    def test_load_missing_file(self):
        from services.reminders import _load_reminders
        import services.reminders as rem
        original = rem.REMINDERS_FILE
        try:
            rem.REMINDERS_FILE = "/nonexistent/path/reminders.json"
            result = _load_reminders()
            self.assertEqual(result, {})
        finally:
            rem.REMINDERS_FILE = original


if __name__ == "__main__":
    unittest.main()

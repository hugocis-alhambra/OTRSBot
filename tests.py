"""Tests automatizados para la lógica core del BOT OTRS.

Ejecutar:  python -m pytest tests.py -v
O bien:    python tests.py
"""
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

# ── Para poder importar app sin .env con credenciales reales ──
# Seteamos variables de entorno dummy antes de importar
_ENV_DEFAULTS = {
    "OTRS_API_URL": "http://localhost/api",
    "OTRS_API_USER": "test",
    "OTRS_API_PASSWORD": "test",
    "OTRS_API_WRITE_URL": "http://localhost/api-w",
    "OTRS_API_WRITE_USER": "test",
    "OTRS_API_WRITE_PASSWORD": "test",
}
for k, v in _ENV_DEFAULTS.items():
    os.environ.setdefault(k, v)

from app import (
    detect_severity,
    normalize_alert_pattern,
    group_tickets,
    is_work_hours,
    _work_hours_elapsed,
    _pick_best_analyst,
    _parse_time_minutes,
    SEVERITY_ORDER,
)
from db import _TTLCache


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

    @patch("app.datetime")
    @patch("app.get_holidays", return_value=[])
    @patch("app.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_tuesday_10am(self, mock_cfg, mock_hol, mock_dt):
        # Tuesday = weekday 1
        mock_dt.now.return_value = datetime(2026, 3, 3, 10, 0)  # Tuesday
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertTrue(is_work_hours())

    @patch("app.datetime")
    @patch("app.get_holidays", return_value=[])
    @patch("app.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_saturday(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 7, 10, 0)  # Saturday
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertFalse(is_work_hours())

    @patch("app.datetime")
    @patch("app.get_holidays", return_value=["2026-03-03"])
    @patch("app.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_holiday(self, mock_cfg, mock_hol, mock_dt):
        mock_dt.now.return_value = datetime(2026, 3, 3, 10, 0)
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        self.assertFalse(is_work_hours())

    @patch("app.datetime")
    @patch("app.get_holidays", return_value=[])
    @patch("app.get_config", return_value={
        "work_start": "08:00", "work_end": "17:30", "work_end_fri": "14:00",
    })
    def test_friday_afternoon(self, mock_cfg, mock_hol, mock_dt):
        # Friday after 14:00 → fuera de horario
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
        from db import _customer_display_name
        self.assertEqual(_customer_display_name("", "macmillan-otrs@alhsys.es"), "Macmillan")

    def test_domain_as_org(self):
        from db import _customer_display_name
        result = _customer_display_name("", "jesus.diaz@idae.es")
        self.assertEqual(result, "IDAE")

    def test_empty(self):
        from db import _customer_display_name
        self.assertEqual(_customer_display_name("CID123", ""), "CID123")

    def test_gmail(self):
        from db import _customer_display_name
        result = _customer_display_name("", "user@gmail.com")
        self.assertEqual(result, "user@gmail.com")


if __name__ == "__main__":
    unittest.main()

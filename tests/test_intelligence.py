"""Tests for MediSync AI supply-chain intelligence engines and HTTP API."""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from app.database import get_connection
from app.seed_data import seed_database
from app.server import dispatch_http_request
from app.service import (
    compute_snapshot,
    handle_copilot_query,
    handle_procurement_action,
    handle_transfer_action,
    import_csv_inventory,
    run_what_if_simulation,
)


class MediSyncIntelligenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_medisync.db"
        self.ref_date = date(2026, 12, 6)
        seed_database(db_path=self.db_path, reference_date=self.ref_date, force=True)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_realistic_example_inventory_and_stockout_prediction(self) -> None:
        with get_connection(self.db_path) as conn:
            snap = compute_snapshot(conn, reference_date=self.ref_date, sync_db=True)

        fc_map = {(f["facility_id"], f["medicine_id"]): f for f in snap["forecasts"]}

        # Exact inventory matrix from Section 4
        self.assertEqual(fc_map[("FAC-A", "MED-X")]["current_stock"], 5.0)
        self.assertEqual(fc_map[("FAC-B", "MED-X")]["current_stock"], 100.0)
        self.assertEqual(fc_map[("FAC-C", "MED-X")]["current_stock"], 20.0)
        self.assertEqual(fc_map[("FAC-A", "MED-Y")]["current_stock"], 80.0)
        self.assertEqual(fc_map[("FAC-B", "MED-Y")]["current_stock"], 10.0)
        self.assertEqual(fc_map[("FAC-C", "MED-Y")]["current_stock"], 15.0)
        self.assertEqual(fc_map[("FAC-A", "MED-Z")]["current_stock"], 20.0)
        self.assertEqual(fc_map[("FAC-B", "MED-Z")]["current_stock"], 15.0)
        self.assertEqual(fc_map[("FAC-C", "MED-Z")]["current_stock"], 120.0)

        # Facility A runs out of Medicine X in ~4 days (CRITICAL)
        med_x_a = fc_map[("FAC-A", "MED-X")]
        self.assertEqual(med_x_a["risk_level"], "CRITICAL")
        self.assertGreaterEqual(med_x_a["days_to_stockout"], 3.0)
        self.assertLessEqual(med_x_a["days_to_stockout"], 5.0)

    def test_fefo_expiry_intelligence_identifies_facility_b_med_x_waste(self) -> None:
        with get_connection(self.db_path) as conn:
            snap = compute_snapshot(conn, reference_date=self.ref_date, sync_db=True)

        exp_map = {(a["facility_id"], a["medicine_id"], a["batch_code"]): a for a in snap["expiry_alerts"]}
        b_med_x = exp_map[("FAC-B", "MED-X", "CX-B01-EXP")]
        self.assertGreater(b_med_x["projected_wasted_units"], 5.0)
        self.assertEqual(b_med_x["recommended_action"], "TRANSFER_SURPLUS")

    def test_redistribution_and_cold_chain_constraints(self) -> None:
        with get_connection(self.db_path) as conn:
            snap = compute_snapshot(conn, reference_date=self.ref_date, sync_db=True)

        # Should propose Medicine X transfer from FAC-B -> FAC-A using expiring batch
        med_x_transfers = [
            t for t in snap["transfers"]
            if t["medicine_id"] == "MED-X" and t["from_facility_id"] == "FAC-B" and t["to_facility_id"] == "FAC-A"
        ]
        self.assertTrue(len(med_x_transfers) >= 1)
        self.assertGreater(med_x_transfers[0]["wastage_prevented_units"], 0)

        # Cold-chain constraint must block FAC-B -> FAC-C for Insulin (MED-INS)
        blocked_ins = [
            b for b in snap["blocked_routes"]
            if b["medicine_id"] == "MED-INS" and b["from_facility_id"] == "FAC-B" and b["to_facility_id"] == "FAC-C"
        ]
        self.assertTrue(len(blocked_ins) >= 1)
        self.assertIn("cold-chain", blocked_ins[0]["reason"].lower())

        # Execute full transfer lifecycle for MED-X (FAC-B -> FAC-A)
        prop_id = med_x_transfers[0]["id"]
        qty = med_x_transfers[0]["quantity"]
        handle_transfer_action(prop_id, "approve", "Tester", db_path=self.db_path)
        res = handle_transfer_action(prop_id, "complete", "Tester", db_path=self.db_path)

        fc_after = {(f["facility_id"], f["medicine_id"]): f for f in res["snapshot"]["forecasts"]}
        self.assertEqual(fc_after[("FAC-A", "MED-X")]["current_stock"], 5.0 + qty)
        self.assertEqual(fc_after[("FAC-B", "MED-X")]["current_stock"], 100.0 - qty)
        self.assertGreater(fc_after[("FAC-A", "MED-X")]["days_to_stockout"], 10.0)

    def test_procurement_and_simulation_and_csv_import(self) -> None:
        # Simulation should not mutate DB
        sim = run_what_if_simulation("FAC-A", "MED-Z", demand_multiplier=2.5, stock_override=None, db_path=self.db_path)
        fc_sim = {(f["facility_id"], f["medicine_id"]): f for f in sim["forecasts"]}
        self.assertLess(fc_sim[("FAC-A", "MED-Z")]["days_to_stockout"], 4.0)

        # CSV import adds batch cleanly
        exp_iso = (self.ref_date + timedelta(days=150)).isoformat()
        csv_text = f"facility_id,medicine_id,batch_code,quantity,expiry_date\nFAC-A,MED-X,CX-IMP01,30,{exp_iso}"
        imp_snap = import_csv_inventory(csv_text, db_path=self.db_path)
        fc_imp = {(f["facility_id"], f["medicine_id"]): f for f in imp_snap["forecasts"]}
        self.assertEqual(fc_imp[("FAC-A", "MED-X")]["current_stock"], 35.0)

        # Receive a recommended procurement order
        pos = imp_snap["procurement"]
        self.assertTrue(len(pos) > 0)
        po = pos[0]
        po_res = handle_procurement_action(po["id"], "receive", "Tester", db_path=self.db_path)
        self.assertEqual(po_res["updated_order"]["status"], "RECEIVED")

        # Copilot answers question deterministically
        ans = handle_copilot_query("Why will Facility A run out and which batches expire?", db_path=self.db_path)
        self.assertIn("answer", ans)
        self.assertTrue(len(ans["answer"]) > 20)

    def test_http_api_end_to_end(self) -> None:
        s_code, _, s_body = dispatch_http_request("GET", "/api/health", db_path=self.db_path)
        self.assertEqual(s_code, 200)
        self.assertEqual(json.loads(s_body)["status"], "ok")

        d_code, _, d_body = dispatch_http_request("GET", "/api/dashboard", db_path=self.db_path)
        self.assertEqual(d_code, 200)
        data = json.loads(d_body)
        self.assertIn("kpis", data)
        self.assertIn("transfers", data)
        self.assertIn("insights", data)
        self.assertIn("matrix", data)

        h_code, h_ctype, h_body = dispatch_http_request("GET", "/", db_path=self.db_path)
        self.assertEqual(h_code, 200)
        self.assertIn("text/html", h_ctype)
        self.assertIn(b"MediSync AI", h_body)

        js_code, _, _ = dispatch_http_request("GET", "/app.js", db_path=self.db_path)
        self.assertEqual(js_code, 200)

        sim_payload = json.dumps({"facility_id": "FAC-A", "medicine_id": "MED-X", "demand_multiplier": 2.0}).encode()
        sim_code, _, _ = dispatch_http_request("POST", "/api/simulate", sim_payload, db_path=self.db_path)
        self.assertEqual(sim_code, 200)

        cop_payload = json.dumps({"question": "Summarize transfer recommendations"}).encode()
        cop_code, _, cop_body = dispatch_http_request("POST", "/api/copilot", cop_payload, db_path=self.db_path)
        self.assertEqual(cop_code, 200)
        self.assertIn("answer", json.loads(cop_body))

        # Validation error check
        bad_code, _, _ = dispatch_http_request("POST", "/api/simulate", b'{"demand_multiplier": 99}', db_path=self.db_path)
        self.assertEqual(bad_code, 422)


if __name__ == "__main__":
    unittest.main()

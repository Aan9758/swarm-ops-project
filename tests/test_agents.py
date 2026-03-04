"""
SwarmOps Production Test Suite
Tests all agents, the supervisor, conflict resolution, routing, and KPI logic.
Run with: pytest tests/ -v
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest
from swarm_ops import (
    DataLoader, InventoryAgent, PricingAgent,
    CustomerAgent, FraudAgent, SupervisorAgent, run_simulation
)
import config


# ── Fixtures ──────────────────────────────────────────
@pytest.fixture(scope="module")
def supervisor():
    DataLoader.reload_all()
    return SupervisorAgent()

@pytest.fixture(scope="module")
def inv():
    DataLoader.reload_all()
    return InventoryAgent()

@pytest.fixture(scope="module")
def pri():
    DataLoader.reload_all()
    return PricingAgent()

@pytest.fixture(scope="module")
def cust():
    DataLoader.reload_all()
    return CustomerAgent()

@pytest.fixture(scope="module")
def fraud():
    DataLoader.reload_all()
    return FraudAgent()


# ── DataLoader Tests ──────────────────────────────────
class TestDataLoader:
    def test_inventory_loads(self):
        inv = DataLoader.inventory()
        assert isinstance(inv, list)
        assert len(inv) >= 4

    def test_pricing_loads(self):
        pri = DataLoader.pricing()
        assert isinstance(pri, list)
        assert len(pri) >= 4

    def test_fraud_rules_load(self):
        fr = DataLoader.fraud_rules()
        assert "rules" in fr
        assert "blacklisted_ips" in fr

    def test_policy_loads(self):
        pol = DataLoader.policy()
        assert len(pol) > 50

    def test_inventory_has_required_columns(self):
        inv = DataLoader.inventory()
        required = {"SKU", "product_name", "stock_mumbai", "stock_delhi",
                    "stock_bangalore", "reorder_point", "unit_cost_inr"}
        for col in required:
            assert col in inv[0], f"Missing column: {col}"


# ── Inventory Agent Tests ──────────────────────────────
class TestInventoryAgent:
    def test_critical_stock_detection(self, inv):
        result = inv.process("SKU-4521 stock in Delhi warehouse dropped to 15 units")
        assert result["action"] == "CRITICAL_REORDER"
        assert result["details"]["status"] == "Critical"
        assert result["details"]["stock_level"] < config.INVENTORY_CRITICAL_THRESHOLD

    def test_normal_stock(self, inv):
        result = inv.process("SKU-9988 stock in Mumbai warehouse at 50 units")
        assert result["details"]["status"] in ("Normal", "Warning")

    def test_sku_extraction(self, inv):
        result = inv.process("Issue with SKU-1122 Samsung")
        assert result["details"]["sku"] == "SKU-1122"

    def test_cost_impact_nonzero_on_critical(self, inv):
        result = inv.process("SKU-4521 Delhi has 10 units only")
        assert result["details"]["cost_impact_inr"] > 0

    def test_reorder_qty_set_on_critical(self, inv):
        result = inv.process("SKU-4521 Delhi down to 5 units")
        assert result["details"]["reorder_qty"] > 0

    def test_agent_health_tracked(self, inv):
        calls_before = inv.health["calls"]
        inv.process("SKU-4521 check stock")
        assert inv.health["calls"] > calls_before


# ── Pricing Agent Tests ────────────────────────────────
class TestPricingAgent:
    def test_price_match_on_big_drop(self, pri):
        result = pri.process("Flipkart dropped price on iPhone 15 case by 12%")
        assert result["action"] in ("PRICE_MATCH", "HOLD_FLOOR_BREACH")

    def test_hold_on_small_diff(self, pri):
        result = pri.process("Amazon dropped Sony WH-1000XM5 by 1%")
        assert result["action"] in ("HOLD", "MONITOR_COMPETITOR")

    def test_confidence_field_present(self, pri):
        result = pri.process("Flipkart sale on iPhone 15 case")
        assert "confidence" in result["details"]

    def test_margin_floor_computed(self, pri):
        result = pri.process("SKU-4521 pricing check")
        assert result["details"]["margin_floor_inr"] > 0

    def test_competitor_name_set(self, pri):
        result = pri.process("Flipkart dropped price on iPhone 15 case by 12%")
        assert result["details"]["competitor_name"] in ("Flipkart", "Amazon", "Meesho")


# ── Customer Agent Tests ───────────────────────────────
class TestCustomerAgent:
    def test_legal_escalation(self, cust):
        result = cust.process(
            "Customer order #IND8821 not delivered in 7 days, threatening consumer forum complaint"
        )
        assert result["action"] == "ESCALATE_LEGAL"
        assert result["severity"] == "CRITICAL"

    def test_delivery_delay_action(self, cust):
        result = cust.process("Order not delivered in 5 days")
        assert result["action"] == "TRACK_AND_COMPENSATE"

    def test_small_refund_auto_approved(self, cust):
        result = cust.process("Customer refund ₹300 for damaged item ticket #RTN001")
        assert result["action"] == "REFUND_AUTO"

    def test_large_refund_manual(self, cust):
        result = cust.process("Customer refund ₹2000 for return")
        assert result["action"] == "REFUND_MANUAL_REVIEW"

    def test_ticket_id_extracted(self, cust):
        result = cust.process("Customer ticket #IND9922 complaint")
        assert result["details"]["ticket_id"] == "IND9922"

    def test_angry_sentiment(self, cust):
        result = cust.process("This is the worst service ever, customer is furious")
        assert result["details"]["sentiment"] == "Angry"


# ── Fraud Agent Tests ──────────────────────────────────
class TestFraudAgent:
    def test_critical_fraud_block(self, fraud):
        result = fraud.process(
            "New account, ₹8500 order, COD, 3 different addresses in last 10 mins from same IP"
        )
        assert result["action"] == "BLOCK_TRANSACTION"
        assert result["details"]["risk_level"] == "Critical"

    def test_low_risk_approve(self, fraud):
        result = fraud.process("Regular customer placing ₹500 order online")
        assert result["action"] == "APPROVE"

    def test_blacklisted_ip_raises_score(self, fraud):
        result = fraud.process("Order from IP 192.168.1.105 suspicious activity")
        assert result["details"]["fraud_score"] > 40

    def test_flags_populated(self, fraud):
        result = fraud.process(
            "New account, ₹8500 order, COD, 3 different addresses from same IP"
        )
        assert len(result["details"]["flags"]) > 0

    def test_score_capped_at_100(self, fraud):
        result = fraud.process(
            "New account ₹9000 COD same IP 3 different addresses blacklisted IP 192.168.1.105"
        )
        assert result["details"]["fraud_score"] <= 100


# ── Supervisor / Routing Tests ─────────────────────────
class TestSupervisor:
    def test_routing_inventory(self, supervisor):
        res = supervisor.process("SKU-4521 Delhi stock low")
        assert "InventoryAgent" in res["routed_to"]

    def test_routing_pricing(self, supervisor):
        res = supervisor.process("Flipkart has lower price on iPhone 15")
        assert "PricingAgent" in res["routed_to"]

    def test_routing_customer(self, supervisor):
        res = supervisor.process("Customer complaint not delivered")
        assert "CustomerAgent" in res["routed_to"]

    def test_routing_fraud(self, supervisor):
        res = supervisor.process("New account from same IP with COD order")
        assert "FraudAgent" in res["routed_to"]

    def test_flash_sale_multi_agent(self, supervisor):
        res = supervisor.process("Flash sale starts in 1 hour, stock critically low")
        assert "InventoryAgent" in res["routed_to"]
        assert "PricingAgent" in res["routed_to"]

    def test_fraud_critical_blocks_all(self, supervisor):
        res = supervisor.process(
            "New account ₹8500 order COD 3 different addresses same IP"
        )
        outcome = res["final_outcome"]
        assert outcome["status"] == "BLOCKED_BY_FRAUD"

    def test_result_has_required_keys(self, supervisor):
        res = supervisor.process("SKU-4521 check inventory")
        for key in ("input", "routed_to", "agent_responses", "final_outcome", "kpi_snapshot", "processing_ms"):
            assert key in res, f"Missing key: {key}"

    def test_processing_ms_positive(self, supervisor):
        res = supervisor.process("SKU-4521 Delhi warehouse")
        assert res["processing_ms"] >= 0

    def test_kpi_inventory_saved_accumulates(self, supervisor):
        b4 = supervisor.kpis["inventory_cost_saved"]
        supervisor.process("SKU-4521 Delhi dropped to 5 units")
        after = supervisor.kpis["inventory_cost_saved"]
        assert after >= b4

    def test_kpi_fraud_blocked_accumulates(self, supervisor):
        b4 = supervisor.kpis["fraud_blocked_count"]
        supervisor.process(
            "New account ₹8500 order COD same IP 3 different addresses"
        )
        assert supervisor.kpis["fraud_blocked_count"] >= b4


# ── Simulation Integration Test ────────────────────────
class TestSimulation:
    def test_simulation_runs_and_returns_all_results(self):
        sup = SupervisorAgent()
        results = run_simulation(sup)
        assert isinstance(results, list)
        assert len(results) >= 5

    def test_simulation_log_file_created(self):
        sup = SupervisorAgent()
        run_simulation(sup)
        assert config.LOG_FILE.exists()

    def test_all_simulation_results_have_outcome(self):
        sup  = SupervisorAgent()
        results = run_simulation(sup)
        for r in results:
            assert "final_outcome" in r
            assert "status" in r["final_outcome"]

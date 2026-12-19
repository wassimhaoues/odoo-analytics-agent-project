"""The tools return measured numbers and refuse what they should (plan 0003 §4)."""
import json
from datetime import datetime, timedelta

from odoo.addons.vela_ai_agent.services import tools
from odoo.tests import TransactionCase, new_test_user, tagged

# Far from any real or demo data in the database
NOON = datetime(2020, 1, 1, 12, 0)
DAY = {"since": "2020-01-01T00:00:00", "until": "2020-01-02T00:00:00"}


@tagged("post_install", "-at_install", "vela")
class TestListAnomalies(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, "ai_tools", "vela_ai_agent.group_ai_user")
        cls.env["vela.analytics.heartbeat"].search([]).unlink()   # pipeline off: local numbers
        cls.alert = cls._alert()

    @classmethod
    def _alert(cls, **vals):
        start = vals.pop("window_start", NOON)
        return cls.env["vela.analytics.alert"].create({
            "alert_type": "checkout_error_spike", "severity": "high",
            "window_start": start, "window_end": start + timedelta(minutes=5),
            "measured": 0.3, "baseline": 0.03, "threshold": 0.06, "sample_size": 40,
            "source": "local", "dataset": "demo", **vals})

    def _call(self, dataset="demo", **arguments):
        return tools.list_anomalies(self.env(user=self.user), dataset, **{**DAY, **arguments})

    def test_numbers_are_ready_to_quote(self):
        result = self._call()
        alert, = result["data"]["alerts"]
        self.assertEqual((alert["measured"], alert["normal"]), ("30.0%", "3.0%"))
        self.assertEqual(alert["sample_size"], 40)
        self.assertEqual(alert["window_start"], "2020-01-01T12:00:00Z")
        self.assertEqual(result["data"]["source"], "local")
        self.assertEqual(result["evidence"],
                         [{"model": "vela.analytics.alert", "id": self.alert.id}])

    def test_filters(self):
        self.assertEqual(self._call(dataset="real")["data"]["total"], 0)
        self.assertEqual(self._call(severity="medium")["data"]["total"], 0)
        self.assertEqual(self._call(alert_type="checkout_error_spike")["data"]["total"], 1)

    def test_bad_arguments_are_refused(self):
        for arguments in (
            {"since": "2015-01-01T00:00:00"},       # five years
            {"since": "2020-01-03T00:00:00"},       # after until
            {"since": "this morning"},
            {"since": 5},
            {"alert_type": "anything"},
            {"severity": "critical"},
        ):
            with self.subTest(arguments), self.assertRaises(tools.ToolError):
                self._call(**arguments)

    def test_long_results_are_cut(self):
        for i in range(tools.MAX_ROWS):
            self._alert(window_start=NOON + timedelta(minutes=5 * (i + 1)))
        data = self._call()["data"]
        self.assertEqual(len(data["alerts"]), tools.MAX_ROWS)
        self.assertEqual(data["total"], tools.MAX_ROWS + 1)
        self.assertTrue(data["truncated"])


@tagged("post_install", "-at_install", "vela")
class TestTools(TransactionCase):
    """Everything goes through run(), like the agent will."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["vela.analytics.heartbeat"].search([]).unlink()   # pipeline off: local numbers
        cls.user = new_test_user(cls.env, "ai_tools", "vela_ai_agent.group_ai_user")
        cls.staff = new_test_user(
            cls.env, "ai_staff", "vela_ai_agent.group_ai_user,stock.group_stock_user,"
            "purchase.group_purchase_user,sales_team.group_sale_salesman_all_leads")
        cls.vendor = cls.env["res.partner"].create({"name": "Test vendor"})
        cls.product = cls.env["product.product"].create({
            "name": "Test laptop", "default_code": "VT-TEST-001", "is_storable": True,
            "seller_ids": [(0, 0, {"partner_id": cls.vendor.id, "price": 10})]})
        cls.analysis = cls._analysis(cls.user)

    @classmethod
    def _analysis(cls, user, dataset="demo"):
        return cls.env["vela.ai.analysis"].create({
            "question": "What happened?", "user_id": user.id, "dataset": dataset})

    @classmethod
    def _metric(cls, minute, numerator, denominator=0, key="checkout_error_ratio", segment="all"):
        start = NOON + timedelta(minutes=minute)
        cls.env["vela.analytics.metric"].create({
            "metric_key": key, "segment": segment, "dataset": "demo", "source": "local",
            "window_start": start, "window_end": start + timedelta(minutes=5),
            "numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else numerator})

    def _run(self, name, analysis=None, **arguments):
        result = tools.run(analysis or self.analysis, name, arguments)
        json.dumps(result)    # it will be sent to the LLM and stored in the trace
        return result

    def _refused(self, message, name, analysis=None, **arguments):
        with self.assertRaisesRegex(tools.ToolError, message):
            self._run(name, analysis, **arguments)

    # ---- the allow-list ------------------------------------------------------------------

    def test_only_known_tools_and_arguments(self):
        self._refused("unknown tool", "unlink")
        self._refused("unknown arguments: dataset", "list_anomalies", dataset="real")
        self._refused("missing arguments: sku", "get_product_availability")
        self._refused("missing arguments: sku", "get_product_availability", sku=None)
        self._refused("text of at most", "get_sale_order", order_name=["S00001"])
        self._refused("text of at most", "get_sale_order", order_name="S\x00")
        self._refused("whole number", "propose_action", kind="follow_up", reason="x", alert_id=10**12)
        self._refused("whole number", "propose_action", kind="follow_up", reason="x", alert_id=True)
        with self.assertRaises(tools.ToolError):
            tools.run(self.analysis, "list_anomalies", "not an object")

    def test_schemas_match_the_functions(self):
        for schema in tools.schemas():
            function, context, *_rest = tools.TOOLS[schema["name"]]
            names = function.__code__.co_varnames[:function.__code__.co_argcount]
            expected = set(names) - {"env", context}
            self.assertEqual(set(schema["parameters"]["properties"]), expected, schema["name"])
        alert = self.env["vela.analytics.alert"]
        offered = tools.TOOLS["list_anomalies"][3]
        for name in ("alert_type", "severity"):
            self.assertEqual(offered[name]["enum"], alert._fields[name].get_values(self.env))

    def test_tools_never_run_in_sudo(self):
        self.assertTrue(self.analysis.env.su)
        self._refused("access denied", "get_purchase_status", sku="VT-TEST-001")
        self._refused("access denied", "get_sale_order", order_name="S00001")

    # ---- metrics -------------------------------------------------------------------------

    def test_ratio_total_is_weighted(self):
        self._metric(0, 1, 1)       # 100 %, on a single checkout
        self._metric(5, 0, 99)
        data = self._run("get_metric_window", metric_key="checkout_error_ratio", **DAY)["data"]
        self.assertEqual(data["total"], {"value": "1.0%", "errors": 1, "checkout_starts": 100})
        self.assertEqual(data["peak"]["value"], "100.0%")
        self.assertEqual(data["windows_measured"], 2)

    def test_count_total_covers_the_hidden_windows(self):
        for i in range(tools.MAX_ROWS + 1):
            self._metric(5 * i, 2, key="events.click")
        result = self._run("get_metric_window", metric_key="events.click", **DAY)
        self.assertEqual(result["data"]["total"], {"value": 2 * (tools.MAX_ROWS + 1)})
        self.assertEqual(len(result["data"]["windows"]), tools.MAX_ROWS)
        self.assertTrue(result["data"]["truncated"])
        self.assertEqual(len(result["evidence"]), tools.MAX_ROWS + 1)

    def test_a_long_period_is_read_by_day(self):
        self._metric(0, 1, 2)
        self._metric(5, 0, 2)
        self._metric(24 * 60, 1, 1)
        month = {"since": "2019-12-10T00:00:00", "until": "2020-01-10T00:00:00"}
        data = self._run("get_metric_window", metric_key="checkout_error_ratio", **month)["data"]
        self.assertEqual(data["days"], [
            {"day": "2020-01-01", "value": "25.0%", "errors": 1, "checkout_starts": 4},
            {"day": "2020-01-02", "value": "100.0%", "errors": 1, "checkout_starts": 1}])
        self.assertEqual(data["total"]["value"], "40.0%")
        self.assertEqual(data["measured_from"], "2020-01-01T12:00:00Z")
        self._refused("31 days", "get_metric_window", metric_key="events.click",
                      since="2019-12-01T00:00:00", until="2020-01-10T00:00:00")

    def test_no_measure_is_not_zero(self):
        data = self._run("get_metric_window", metric_key="events.click", **DAY)["data"]
        self.assertIsNone(data["total"])
        self.assertIsNone(data["peak"])

    def test_segments(self):
        self._metric(0, 4, key="add_to_cart", segment="product:VT-TEST-001")
        data = self._run("get_metric_window", metric_key="add_to_cart",
                         segment="product:VT-TEST-001", **DAY)["data"]
        self.assertEqual(data["total"], {"value": 4})
        for key, segment in (("add_to_cart", "all"), ("add_to_cart", "product:NOPE"),
                             ("events.click", "device:"), ("events.click", "device:fridge"),
                             ("checkout_error_ratio", "source:google"), ("events.click", "")):
            with self.subTest(segment):
                self._refused("", "get_metric_window", metric_key=key, segment=segment, **DAY)
        self._refused("metric_key must be", "get_metric_window", metric_key="password")

    # ---- Odoo records --------------------------------------------------------------------

    def test_order_without_customer_data(self):
        customer = self.env["res.partner"].create({
            "name": "Secret Person", "email": "secret@example.com", "phone": "+216 00 000 000"})
        order = self.env["sale.order"].create({
            "partner_id": customer.id, "client_order_ref": "Secret ref",
            "order_line": [
                (0, 0, {"product_id": self.product.id, "product_uom_qty": 2, "price_unit": 50,
                        "name": "Engraved for Secret Person", "tax_ids": [(5,)]}),
                (0, 0, {"display_type": "line_note", "name": "Call Secret Person"})]})
        result = self._run("get_sale_order", self._analysis(self.staff), order_name=order.name)
        self.assertNotIn("secret", json.dumps(result).lower())
        self.assertEqual(result["data"]["total"], 100)
        line, = result["data"]["lines"]
        self.assertEqual((line["sku"], line["quantity"]), ("VT-TEST-001", 2))
        self._refused("no order", "get_sale_order", self._analysis(self.staff), order_name="NOPE")

    def _order(self, date, quantities, confirm=True):
        order = self.env["sale.order"].create({
            "partner_id": self.env["res.partner"].create({"name": "Secret Person"}).id,
            "order_line": [(0, 0, {"product_id": product.id, "product_uom_qty": quantity,
                                   "price_unit": 50, "tax_ids": [(5,)]})
                           for product, quantity in quantities]})
        if confirm:
            order.action_confirm()
        order.date_order = date
        return order

    def test_sales(self):
        Category, Product = self.env["product.public.category"], self.env["product.product"]
        phones, headphones = Category.create([{"name": "Test phones"}, {"name": "Test headphones"}])
        phone, headphone = Product.create([
            {"name": "Phone", "default_code": "VT-TEST-201", "public_categ_ids": [(6, 0, phones.ids)]},
            {"name": "Headphone", "default_code": "VT-TEST-202",
             "public_categ_ids": [(6, 0, headphones.ids)]}])
        delivery = Product.create({"name": "Delivery", "type": "service"})
        first = self._order(NOON, [(phone, 2), (headphone, 5), (delivery, 1)])
        second = self._order(NOON + timedelta(hours=1), [(phone, 1)])
        self._order(NOON, [(phone, 10)], confirm=False)          # a cart, not a sale
        self._order(NOON, [(phone, 20)])._action_cancel()
        self._order(NOON + timedelta(days=3), [(phone, 40)])     # another day
        staff = self._analysis(self.staff)

        result = self._run("get_sales", staff, category="test PHONES", **DAY)
        data = result["data"]
        self.assertEqual((data["units_sold"], data["orders"], data["scope"]), (3, 2, "all orders"))
        self.assertEqual(list(data["amount"].values()), [150])
        self.assertEqual({item["id"] for item in result["evidence"]}, set((first + second).ids))
        self.assertNotIn("secret", json.dumps(result).lower())

        data = self._run("get_sales", staff, **DAY)["data"]
        self.assertEqual([(p["sku"], p["units"]) for p in data["products"]],
                         [("VT-TEST-202", 5), ("VT-TEST-201", 3)])
        self.assertEqual((data["units_sold"], list(data["amount"].values())), (8, [400]))
        self.assertEqual(self._run("get_sales", staff, sku="VT-TEST-202", **DAY)["data"]["units_sold"], 5)
        data = self._run("get_sales", staff, sku="VT-TEST-001", **DAY)["data"]
        self.assertEqual((data["units_sold"], data["orders"], data["products"]), (0, 0, []))

        # Demo visitors order too, without an Odoo order. Never shown in real data
        self.assertIsNone(data["simulated_sales"]["orders_of_all_products"])
        self._metric(0, 7, key="events.order_confirmed")
        data = self._run("get_sales", staff, **DAY)["data"]["simulated_sales"]
        self.assertEqual((data["orders_of_all_products"], data["units_sold"]), (7, None))    # unknown
        for minute, count, code in ((0, 4, "VT-TEST-201"), (5, 1, "VT-TEST-201"), (5, 9, "VT-TEST-202"),
                                    (5, 1, "VT-GONE-001")):
            self._metric(minute, count, key="order_confirmed", segment=f"product:{code}")
        result = self._run("get_sales", staff, category="Test phones", **DAY)
        data = result["data"]["simulated_sales"]
        self.assertEqual(data["products"], [{"sku": "VT-TEST-201", "product": "Phone", "units": 5}])
        self.assertEqual((data["units_sold"], result["data"]["units_sold"]), (5, 3))    # never mixed
        self.assertEqual(sum(e["model"] == "vela.analytics.metric" for e in result["evidence"]), 2)
        data = self._run("get_sales", staff, **DAY)["data"]["simulated_sales"]
        self.assertEqual([p["units"] for p in data["products"]], [9, 5, 1])
        for code, units in (("VT-TEST-202", 9), ("VT-TEST-001", 0)):
            data = self._run("get_sales", staff, sku=code, **DAY)["data"]["simulated_sales"]
            self.assertEqual(data["units_sold"], units)
        real = self._run("get_sales", self._analysis(self.staff, "real"), **DAY)["data"]
        self.assertNotIn("simulated_sales", real)
        self.assertEqual(real["units_sold"], 8)

        self._refused("one of: .*Test phones", "get_sales", staff, category="phone", **DAY)
        self._refused("access denied", "get_sales", **DAY)
        own_orders = new_test_user(self.env, "ai_seller",
                                   "vela_ai_agent.group_ai_user,sales_team.group_sale_salesman")
        self.assertIn("only the orders", self._run(
            "get_sales", self._analysis(own_orders), **DAY)["data"]["scope"])

    def test_find_products(self):
        category = self.env["product.public.category"].create({"name": "Test keypads"})
        self.product.is_published = True
        self.product.public_categ_ids = category
        self.env["product.product"].create({    # not published: the shop does not show it
            "name": "Test laptop, hidden", "default_code": "VT-TEST-009"})
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.env.ref("stock.stock_location_stock"), 7)
        staff = self._analysis(self.staff)
        for query in ("test laptops", "LAPTOP test", "keypad test", "VT-TEST-0"):
            with self.subTest(query):
                result = self._run("find_products", staff, query=query)
                product, = result["data"]["products"]
                self.assertEqual((product["sku"], product["on_hand"]), ("VT-TEST-001", 7))
        self.assertEqual(result["evidence"],
                         [{"model": "product.template", "id": self.product.product_tmpl_id.id}])
        # Without the Inventory group: the product, not its stock
        data = self._run("find_products", query="test laptop")["data"]
        self.assertNotIn("on_hand", data["products"][0])
        self.assertIn("may not read", data["stock"])
        # Nothing found, or nothing asked: the categories help to ask again
        for query in ("no such thing", None, "%"):
            with self.subTest(query):
                data = self._run("find_products", staff, query=query)["data"]
                self.assertNotIn("products", data if query != "no such thing" else {})
                self.assertIn({"category": "Test keypads", "products": 1}, data["categories"])

    def test_top_products(self):
        self._metric(0, 2, key="add_to_cart", segment="product:VT-TEST-001")
        self._metric(5, 3, key="add_to_cart", segment="product:VT-TEST-001")
        self._metric(5, 4, key="add_to_cart", segment="product:VT-GONE-001")
        self._metric(5, 99, key="events.add_to_cart")
        result = self._run("get_top_products", **DAY)
        self.assertEqual(result["data"]["products"], [
            {"sku": "VT-TEST-001", "product": "Test laptop", "added_to_cart": 5},
            {"sku": "VT-GONE-001", "product": None, "added_to_cart": 4}])
        self.assertEqual(len(result["evidence"]), 3)

    def test_most_viewed_products(self):
        self._metric(0, 9, key="add_to_cart", segment="product:VT-GONE-001")
        self._metric(0, 6, key="product_view", segment="product:VT-TEST-001")
        self._metric(5, 2, key="product_view", segment="product:VT-TEST-001")
        result = self._run("get_top_products", by="views", **DAY)
        self.assertEqual(result["data"]["ranked_by"], "views")
        self.assertEqual(result["data"]["products"], [
            {"sku": "VT-TEST-001", "product": "Test laptop", "views": 8}])
        data = self._run("get_metric_window", metric_key="product_view",
                         segment="product:VT-TEST-001", **DAY)["data"]
        self.assertEqual(data["total"], {"value": 8})
        self._refused("by must be one of", "get_top_products", by="sales", **DAY)

    def test_number_of_ranked_products(self):
        for i in range(12):
            self._metric(0, 20 - i, key="product_view", segment=f"product:VT-GONE-{i:03}")
        data = self._run("get_top_products", by="views", **DAY)["data"]
        self.assertEqual((len(data["products"]), data["total"], data["truncated"]), (10, 12, True))
        data = self._run("get_top_products", by="views", limit=50, **DAY)["data"]
        self.assertEqual((len(data["products"]), data["truncated"]), (12, False))
        self._refused("above zero", "get_top_products", limit=0, **DAY)
        self._refused("between 1 and 50", "get_top_products", limit=51, **DAY)

    def test_least_viewed_products(self):
        """Zero is said for a product on sale, never when nothing was measured."""
        self.env["product.template"].search([("is_published", "=", True)]).is_published = False
        seen, unseen, _hidden = self.env["product.template"].create([
            {"name": name, "default_code": sku, "is_published": published, "sale_ok": True}
            for name, sku, published in (("Seen", "VT-TEST-101", True), ("Unseen", "VT-TEST-102", True),
                                         ("Hidden", "VT-TEST-103", False))])
        least = {"by": "views", "order": "least", **DAY}
        self.assertEqual(self._run("get_top_products", **least)["data"]["products"], [])

        self._metric(0, 6, key="product_view", segment=f"product:{seen.default_code}")
        self._metric(0, 1, key="product_view", segment="product:VT-GONE-001")
        result = self._run("get_top_products", **least)
        self.assertEqual(result["data"]["products"], [
            {"sku": "VT-TEST-102", "product": "Unseen", "views": 0},
            {"sku": "VT-TEST-101", "product": "Seen", "views": 6}])
        self.assertEqual((result["data"]["total"], result["data"]["with_zero"]), (2, 1))
        self.assertEqual(result["evidence"][0], {"model": "product.template", "id": unseen.id})
        self.assertEqual(result["evidence"][1]["model"], "vela.analytics.metric")
        self._refused("order must be one of", "get_top_products", order="worst", **DAY)

    def test_availability(self):
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.env.ref("stock.stock_location_stock"), 7)
        result = self._run("get_product_availability", self._analysis(self.staff), sku="VT-TEST-001")
        self.assertEqual(result["data"]["total"], {"on_hand": 7, "free": 7, "forecast": 7})
        self.assertEqual(result["evidence"], [{"model": "product.product", "id": self.product.id}])
        self._refused("no product", "get_product_availability", sku="NOPE")
        self.product.copy({"default_code": "VT-TEST-001"})
        self._refused("several products", "get_product_availability", sku="VT-TEST-001")

    def test_a_model_means_all_its_variants(self):
        """Alerts say VT-TEST-002, stock and purchases say VT-TEST-002-1."""
        attribute = self.env["product.attribute"].create({
            "name": "Test color", "value_ids": [(0, 0, {"name": "Red"}), (0, 0, {"name": "Blue"})]})
        red, blue = self.env["product.template"].create({
            "name": "Test phone", "is_storable": True,
            "seller_ids": [(0, 0, {"partner_id": self.vendor.id, "price": 10})],
            "attribute_line_ids": [(0, 0, {
                "attribute_id": attribute.id, "value_ids": [(6, 0, attribute.value_ids.ids)]})],
        }).product_variant_ids
        red.default_code, blue.default_code = "VT-TEST-002-1", "VT-TEST-002-2"
        stock = self.env.ref("stock.stock_location_stock")
        self.env["stock.quant"]._update_available_quantity(red, stock, 3)
        self.env["stock.quant"]._update_available_quantity(blue, stock, 4)
        staff = self._analysis(self.staff)

        data = self._run("get_product_availability", staff, sku="VT-TEST-002")["data"]
        self.assertEqual(data["total"]["on_hand"], 7)
        self.assertEqual([v["on_hand"] for v in data["variants"]], [3, 4])
        data = self._run("get_product_availability", staff, sku="VT-TEST-002-2")["data"]
        self.assertEqual(data["total"]["on_hand"], 4)


        # Several products: the code adds, and counts each variant once
        self.env["stock.quant"]._update_available_quantity(self.product, stock, 10)
        data = self._run("get_product_availability", staff,
                         sku="VT-TEST-001, VT-TEST-002, VT-TEST-002-1,")["data"]
        self.assertEqual(data["total"]["on_hand"], 17)
        self.assertEqual(data["products_counted"], 2)
        self.assertEqual([p["on_hand"] for p in data["products"]], [10, 7, 3])
        self._refused("'NOPE'", "get_product_availability", staff, sku="VT-TEST-001,NOPE")
        self._refused("at most 50", "get_product_availability", staff,
                      sku=",".join(f"X{i}" for i in range(51)))
        self._refused("no product", "get_product_availability", staff, sku=" , ")

        self._refused("no product", "get_product_availability", staff, sku="VT-TEST")
        self._refused("no product", "get_product_availability", staff, sku="VT-TEST-00_")
        self._refused("use product:VT-TEST-002", "get_metric_window", metric_key="add_to_cart",
                      segment="product:VT-TEST-002-1")
        self._refused("VT-TEST-002-1, VT-TEST-002-2", "propose_action",
                      **self._replenish(sku="VT-TEST-002"))
        self._run("propose_action", **self._replenish(sku="VT-TEST-002-2"))

    def test_purchases_in_the_unit_of_the_product(self):
        dozen = self.env.ref("uom.product_uom_dozen")
        draft, confirmed, cancelled = self.env["purchase.order"].create([{
            "partner_id": self.vendor.id,
            "order_line": [(0, 0, {"product_id": self.product.id, "product_qty": quantity,
                                   "uom_id": unit.id, "price_unit": 10})],
        } for quantity, unit in ((5, self.product.uom_id), (1, dozen), (9, dozen))])
        confirmed.button_confirm()
        cancelled.button_cancel()
        data = self._run("get_purchase_status", self._analysis(self.staff), sku="VT-TEST-001")["data"]
        self.assertEqual(data["quantity_in_unconfirmed_requests"], 5)
        self.assertEqual(data["confirmed_quantity_to_receive"], 12)
        self.assertEqual({line["order"] for line in data["lines"]}, {draft.name, confirmed.name})

    # ---- the only tool that writes -------------------------------------------------------

    def _replenish(self, **arguments):
        return {"kind": "replenishment", "reason": "Demand spike", "sku": "VT-TEST-001",
                "quantity": 5, **arguments}

    def test_proposal_stays_pending(self):
        orders = self.env["purchase.order"].search_count([])
        result = self._run("propose_action", **self._replenish())
        proposal = self.env["vela.ai.proposal"].browse(result["data"]["proposal_id"])
        self.assertEqual((proposal.state, proposal.quantity), ("pending", 5))
        self.assertEqual(proposal.product_id, self.product)
        self.assertEqual(proposal.user_id, self.user)
        self.assertEqual(self.env["purchase.order"].search_count([]), orders)
        self._refused("already made", "propose_action", **self._replenish())

    def test_bad_proposals_are_refused(self):
        self.env["ir.config_parameter"].set_int("vela_ai_agent.max_quantity", 10)
        for message, arguments in (
            ("between 1 and 10", {"quantity": 11}), ("between 1 and 10", {"quantity": None}),
            ("whole number", {"quantity": -5}), ("whole number", {"quantity": 1.5}),
            ("needs a sku", {"sku": None}), ("no product", {"sku": "NOPE"}),
            ("reason is required", {"reason": "  "}), ("kind must be", {"kind": "discount"}),
            ("only for a replenishment", {"kind": "follow_up"}),
        ):
            with self.subTest(arguments):
                self._refused(message, "propose_action", **self._replenish(**arguments))
        self.product.seller_ids.unlink()
        self._refused("no vendor", "propose_action", **self._replenish())
        self.assertFalse(self.env["vela.ai.proposal"].search([("analysis_id", "=", self.analysis.id)]))

    def test_alert_of_the_same_dataset(self):
        alert = TestListAnomalies._alert.__func__(type(self))
        follow_up = {"kind": "follow_up", "reason": "Check the payment page", "alert_id": alert.id}
        self._refused("no alert", "propose_action", self._analysis(self.user, "real"), **follow_up)
        result = self._run("propose_action", **follow_up)
        proposal = self.env["vela.ai.proposal"].browse(result["data"]["proposal_id"])
        self.assertEqual(proposal.alert_id, alert)
        self.assertIn({"model": "vela.analytics.alert", "id": alert.id}, result["evidence"])

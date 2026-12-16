import json
from pathlib import Path
import tempfile
import unittest

from publish import ordered_backends, prepare


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.values = {
            "AZURE_SUBSCRIPTION_ID": "subscription",
            "AZURE_RESOURCE_GROUP_NAME": "group",
            "API_MANAGEMENT_SERVICE_NAME": "service",
            "ALLOWED_IP_ADDRESS": "192.0.2.1",
        }

    def add(self, name, data):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data))

    def test_restores_secrets_and_detaches_owners_without_modifying_source(self):
        named = "named values/allowed-ip-address/namedValueInformation.json"
        self.add(named, {"properties": {"displayName": "allowed-ip-address", "secret": True}})
        subscription = "subscriptions/example/subscriptionInformation.json"
        self.add(subscription, {"properties": {"ownerId": "missing-user", "scope": "/apis", "state": "active"}})
        self.add("policy.xml", "<policies>{{allowed-ip-address}}</policies>")
        destination = self.root / "prepared"
        report = prepare(self.source, destination, self.values)
        self.assertEqual(json.loads((destination / named).read_text())["properties"]["value"], "192.0.2.1")
        self.assertNotIn("ownerId", json.loads((destination / subscription).read_text())["properties"])
        self.assertIn("ownerId", json.loads((self.source / subscription).read_text())["properties"])
        self.assertEqual(report["detachedSubscriptions"], ["example"])

    def test_missing_policy_secret_fails_before_publishing(self):
        self.add("apis/private/policy.xml", '<policies><inbound>{{missing-secret}}</inbound></policies>')
        with self.assertRaisesRegex(ValueError, "missing-secret"):
            prepare(self.source, self.root / "prepared", self.values)

    def test_ignores_commented_references_and_preserves_key_vault(self):
        self.add("policy.xml", "<policies><!-- {{unused}} --></policies>")
        named = "named values/vault/namedValueInformation.json"
        reference = {"secretIdentifier": "https://example.vault.azure.net/secrets/key"}
        self.add(named, {"properties": {"displayName": "vault", "secret": True, "keyVault": reference}})
        prepare(self.source, self.root / "prepared", self.values)
        self.assertEqual(json.loads((self.root / "prepared" / named).read_text())["properties"]["keyVault"], reference)

    def test_orders_backend_pool_members_before_pools(self):
        self.add("backends/a-pool/backendInformation.json", {
            "properties": {"pool": {"services": [{"id": "/backends/z-member"}]}}
        })
        self.add("backends/z-member/backendInformation.json", {"properties": {"url": "https://example.com"}})
        self.assertEqual([p.parent.name for p in ordered_backends(self.source)], ["z-member", "a-pool"])

    def test_rejects_missing_backend_pool_members_before_publishing(self):
        self.add("backends/pool/backendInformation.json", {
            "properties": {"pool": {"services": [{"id": "/backends/missing"}]}}
        })
        with self.assertRaisesRegex(ValueError, "backend pool dependencies"):
            prepare(self.source, self.root / "prepared", self.values)

    def test_handles_duplicate_product_subscriptions_after_detaching_owners(self):
        product = "products/example/productInformation.json"
        self.add(product, {"properties": {"subscriptionsLimit": 1}})
        for name in ("first", "second"):
            self.add(f"subscriptions/{name}/subscriptionInformation.json", {
                "properties": {"ownerId": name, "scope": "/products/example", "state": "active"}
            })
        prepare(self.source, self.root / "prepared", self.values)
        self.assertEqual(json.loads((self.root / "prepared" / product).read_text())["properties"]["subscriptionsLimit"], 2)
        self.assertEqual(json.loads((self.source / product).read_text())["properties"]["subscriptionsLimit"], 1)

    def test_defers_unmappable_wsdl_policy_without_deleting_original(self):
        self.add("apis/soap/specification.wsdl", "<definitions />")
        policy = "apis/soap/operations/old-guid/policy.xml"
        self.add(policy, "<policies />")
        report = prepare(self.source, self.root / "prepared", self.values)
        self.assertTrue((self.source / policy).exists())
        self.assertFalse((self.root / "prepared" / policy).exists())
        self.assertIn("Deferred unmappable SOAP operation policy: soap/old-guid", report["changes"])


if __name__ == "__main__":
    unittest.main()

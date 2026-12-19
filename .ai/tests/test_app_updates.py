"""Read-only App Update API tests; fake R2 only (never hosting / real credentials)."""
import io
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from botocore.exceptions import ClientError

from app import create_app
from app.modules.app_updates import service


class FakeR2:
    def __init__(self, manifest=None):
        self.manifest = manifest if manifest is not None else {
            "version": "1.0.2", "version_code": 2,
            "apk_key": "kallah-pos-v1.0.2.apk", "sha256": "A" * 64,
            "force_update": False, "release_notes": "Fixes",
        }
        self.get_keys = []
        self.head_keys = []
        self.signed = []
        self.manifest_error = None
        self.head_error = None
        self.sign_error = None
        self.body = None

    def get_object(self, *, Bucket, Key):
        self.get_keys.append((Bucket, Key))
        if self.manifest_error:
            raise self.manifest_error
        raw = (self.manifest if isinstance(self.manifest, bytes)
               else json.dumps(self.manifest).encode("utf-8"))
        self.body = io.BytesIO(raw)
        return {"Body": self.body, "ContentLength": len(raw)}

    def head_object(self, *, Bucket, Key):
        self.head_keys.append((Bucket, Key))
        if self.head_error:
            raise self.head_error
        return {"ContentLength": 12345}

    def generate_presigned_url(self, operation_name, *, Params, ExpiresIn):
        self.signed.append((operation_name, Params, ExpiresIn))
        if self.sign_error:
            raise self.sign_error
        return "https://r2.example.invalid/download?X-Amz-Signature=REDACTED"


def r2_error(code):
    return ClientError({"Error": {"Code": code, "Message": "PRIVATE_R2_CREDENTIAL_CANARY"}}, "HeadObject")


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        # Isolate unit tests from whichever hosted mount happens to run them.
        from app.core import config

        self.test_root = tempfile.TemporaryDirectory()
        self.addCleanup(self.test_root.cleanup)
        isolated_root = Path(self.test_root.name) / "app-root"
        isolated_root.mkdir()
        self.root_patch = patch.object(config, "_ROOT", isolated_root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.environment_patch = patch.dict(os.environ, {}, clear=True)
        self.environment_patch.start()
        self.addCleanup(self.environment_patch.stop)

        self.r2 = FakeR2()
        self.client_patch = patch.object(service, "get_r2_client", return_value=self.r2)
        self.bucket_patch = patch.object(service, "bucket_name", return_value="kallah")
        self.client_patch.start()
        self.bucket_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.addCleanup(self.bucket_patch.stop)
        self.app = create_app({"TESTING": True})
        self.client = self.app.test_client()

    def get(self, app="kallah-pos", platform="android"):
        return self.client.get(f"/api/v1/app-updates/latest?app={app}&platform={platform}")

    def test_dev_release_requires_a_session_and_matching_platform_and_manifest(self):
        from app.modules.auth import service as auth

        path = "/api/v1/app-updates/latest?app=kallah-pos&platform=android"
        with patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "dev"}):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.r2.get_keys, [])
            headers = {"Authorization": "Bearer TEST", "X-Kallah-Env": "dev"}
            with patch.object(auth, "authenticate_access_token",
                              return_value={"registered_platform": "android"}):
                self.assertEqual(self.client.get(path, headers={**headers, "X-Kallah-Env": "tst"}).status_code, 409)
                self.assertEqual(self.client.get(path.replace("android", "windows"), headers=headers).status_code, 403)
                self.assertEqual(self.client.get(path, headers=headers).status_code, 503)
                self.assertEqual(self.r2.get_keys, [])
                with patch.object(service, "bucket_name", return_value="kallah-dev"):
                    self.r2.manifest["environment"] = "tst"
                    self.assertEqual(self.client.get(path, headers=headers).status_code, 503)
                    self.assertEqual(self.r2.signed, [])
                    self.r2.manifest["environment"] = "dev"
                    response = self.client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.get_json()["data"]["environment"], "dev")
                    self.assertEqual(self.r2.signed[0][1]["Bucket"], "kallah-dev")

    def test_prd_release_allows_legacy_manifest_and_rejects_foreign_manifest(self):
        with patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "prd"}):
            for marker in (None, "prd", "dev", "tst"):
                if marker is None:
                    self.r2.manifest.pop("environment", None)
                else:
                    self.r2.manifest["environment"] = marker
                self.r2.signed.clear()
                response = self.get()
                if marker in ("dev", "tst"):
                    self.assertEqual(response.status_code, 503)
                    self.assertFalse(self.r2.signed)
                else:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(self.r2.signed[0][1]["Bucket"], "kallah")

    def test_existing_null_template_is_unpublished_without_signing(self):
        self.r2.manifest = {"version": None, "version_code": None, "apk_key": None,
                            "sha256": None, "force_update": False, "release_notes": ""}
        response = self.get()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertFalse(data["release_available"])
        self.assertIsNone(data["download_url"])
        self.assertEqual(self.r2.head_keys, [])
        self.assertEqual(self.r2.signed, [])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_android_release_is_scoped_and_signed_ten_minutes(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertTrue(data["release_available"])
        self.assertEqual(data["version_code"], 2)
        self.assertEqual(data["sha256"], "a" * 64)
        self.assertEqual(data["file_size_bytes"], 12345)
        self.assertEqual(data["url_expires_in_seconds"], 600)
        self.assertEqual(self.r2.get_keys, [("kallah", "app-updates/kallah-pos/android/latest.json")])
        self.assertEqual(self.r2.head_keys, [("kallah", "app-updates/kallah-pos/android/releases/kallah-pos-v1.0.2.apk")])
        method, params, expiry = self.r2.signed[0]
        self.assertEqual(method, "get_object")
        self.assertEqual(expiry, 600)
        self.assertEqual(params["Key"], self.r2.head_keys[0][1])
        self.assertNotIn("PRIVATE_R2_CREDENTIAL_CANARY", str(data))

    def test_full_r2_key_and_future_apps(self):
        self.r2.manifest["apk_key"] = "app-updates/kallah-mybook/android/releases/book-v1.0.2.apk"
        response = self.get(app="kallah-mybook")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.r2.head_keys[0][1], self.r2.manifest["apk_key"])

    def test_windows_installer_uses_same_endpoint(self):
        self.r2.manifest = {"version": "1.0.2", "version_code": 2,
                            "artifact_key": "kallah-myhome-v1.0.2.msix", "sha256": "b" * 64,
                            "force_update": True, "release_notes": "Windows release"}
        response = self.get(app="kallah-myhome", platform="windows")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["data"]["force_update"])
        self.assertEqual(self.r2.head_keys[0][1],
                         "app-updates/kallah-myhome/windows/releases/kallah-myhome-v1.0.2.msix")

    def test_invalid_query_rejected_without_touching_r2(self):
        urls = ["/api/v1/app-updates/latest", "/api/v1/app-updates/latest?app=kallah-pos",
                "/api/v1/app-updates/latest?app=kallah-pos&platform=android&unexpected=1",
                "/api/v1/app-updates/latest?app=kallah-pos&app=kallah-mybook&platform=android",
                "/api/v1/app-updates/latest?app=../private&platform=android",
                "/api/v1/app-updates/latest?app=kallah-pos&platform=linux"]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.r2.get_keys, [])
        self.assertEqual(self.r2.head_keys, [])

    def test_path_escape_wrong_extensions_and_invalid_hash_rejected(self):
        keys = ["../secret.apk", "app-updates/other/android/releases/evil.apk",
                "app-updates/kallah-pos/android/releases/nested/evil.apk",
                "https://evil.invalid/evil.apk", "evil.exe", "evil..apk"]
        for key in keys:
            with self.subTest(key=key):
                self.r2.manifest["apk_key"] = key
                response = self.get()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.get_json()["error"]["code"], "UPDATE_MANIFEST_INVALID")
        self.r2.manifest["apk_key"] = "valid.apk"
        self.r2.manifest["sha256"] = "wrong"
        self.assertEqual(self.get().status_code, 503)
        self.assertEqual(self.r2.head_keys, [])
        self.assertEqual(self.r2.signed, [])

    def test_partial_metadata_rejected(self):
        self.r2.manifest["version_code"] = None
        self.assertEqual(self.get().status_code, 503)
        self.r2.manifest["version_code"] = True
        self.assertEqual(self.get().status_code, 503)
        self.r2.manifest["version_code"] = 2
        self.r2.manifest["force_update"] = "yes"
        self.assertEqual(self.get().status_code, 503)
        self.assertEqual(self.r2.signed, [])

    def test_malformed_and_oversized_json_never_sign(self):
        for bad in [b"{bad", b"[]", b"\xff", b" " * (service.MAX_MANIFEST_BYTES + 1)]:
            with self.subTest(bad=bad[:20]):
                self.r2.manifest = bad
                response = self.get()
                self.assertEqual(response.status_code, 503)
        self.assertEqual(self.r2.head_keys, [])
        self.assertEqual(self.r2.signed, [])

    def test_storage_errors_are_secret_safe_and_missing_manifest_is_404(self):
        self.r2.manifest_error = r2_error("NoSuchKey")
        self.assertEqual(self.get().status_code, 404)
        self.r2.manifest_error = r2_error("AccessDenied")
        response = self.get()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE_R2_CREDENTIAL_CANARY", response.get_data(as_text=True))
        self.r2.manifest_error = None
        self.r2.head_error = r2_error("NotFound")
        self.assertEqual(self.get().status_code, 404)
        self.r2.head_error = r2_error("AccessDenied")
        response = self.get()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE_R2_CREDENTIAL_CANARY", response.get_data(as_text=True))
        self.assertEqual(self.r2.signed, [])

    def test_signed_url_failure_never_exposes_provider_exception(self):
        self.r2.sign_error = RuntimeError("PRIVATE_R2_CREDENTIAL_CANARY")
        response = self.get()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE_R2_CREDENTIAL_CANARY", response.get_data(as_text=True))

class MonitoringDashboardTests(unittest.TestCase):
    def test_credentials_and_https_are_required_before_any_provider_access(self):
        from werkzeug.security import generate_password_hash
        from app.modules.diagnostics import routes

        from app.core import config

        env = {"KALLAH_DEPLOY_ENV": "dev", "CHECK_USERNAME": "diagnostic",
               "CHECK_PASSWORD_HASH": generate_password_hash("test-password"),
               "CHECK_SESSION_SECRET": "s" * 32}
        local_report = {"environment": "dev", "api": "ok"}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "_ROOT", Path(folder) / "app-root"), \
                patch.dict(os.environ, env, clear=True), \
                patch.object(routes, "_environment_snapshot", return_value=local_report) as local, \
                patch.object(routes, "_remote_snapshot", side_effect=lambda env, secret: {
                    "environment": env, "api": "unavailable",
                }) as remote:
            client = create_app({"TESTING": True}).test_client()
            secure = "https://api.kallah.in"
            self.assertEqual(client.get("/check").status_code, 403)
            response = client.get("/check", base_url=secure)
            self.assertEqual(response.status_code, 401)
            self.assertIn("Basic", response.headers["WWW-Authenticate"])
            self.assertEqual(client.get("/api/v1/diagnostics/environment", base_url=secure).status_code, 401)
            self.assertEqual(client.get("/check", base_url=secure, auth=("diagnostic", "wrong")).status_code, 401)
            local.assert_not_called()
            remote.assert_not_called()
            response = client.get("/check", base_url=secure, auth=("diagnostic", "test-password"))
            self.assertEqual(response.status_code, 200)
            for sector in ("DEV", "TST", "PRD"):
                self.assertIn(sector, response.get_data(as_text=True))
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            local.assert_called_once_with("dev")
            self.assertEqual(remote.call_count, 2)

            with patch.object(routes, "time", return_value=600):
                token = routes._probe_token("tst", env["CHECK_SESSION_SECRET"].encode(), 10)
                path = "/api/v1/diagnostics/environment"
                self.assertEqual(client.get(path, base_url=secure, headers={
                    "Authorization": "Bearer " + token,
                }).status_code, 401)
                token = routes._probe_token("dev", env["CHECK_SESSION_SECRET"].encode(), 10)
                self.assertEqual(client.get(path, base_url=secure, headers={
                    "Authorization": "Bearer " + token,
                }).status_code, 200)


class HostedEnvironmentTests(unittest.TestCase):
    def test_scoped_config_and_header_cannot_select_other_db(self):
        from app.core import config, database
        from app.integrations.r2 import bucket_name
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder) / "api.kallah.in" / "tst"
            root.mkdir(parents=True)
            values = {
                "DB_NAME_TST": "dnatechy_kallah_tst",
                "DB_USER_TST": "test_db", "DB_PASSWORD_TST": "test_db_password",
                "R2_BUCKET_TST": "kallah-tst", "R2_ACCESS_KEY_ID_TST": "test_r2",
                "R2_SECRET_ACCESS_KEY_TST": "test_r2_secret",
                "APP_SECRET_KEY_TST": "s" * 32,
                "KALLAH_SQLITE_KEK_HEX_TST": "11" * 32,
                "KALLAH_LEASE_PRIVATE_KEY_HEX_TST": "22" * 32,
                "KALLAH_LICENSE_KEY_KEK_HEX_TST": "33" * 32,
                "R2_ENDPOINT_URL": "https://test.invalid",
                "KALLAH_DEVICE_TEST_ENABLED": "true",
                "R2_BUCKET": "kallah", "DB_NAME": "legacy_live",
                "DB_USER": "legacy_user", "R2_ACCESS_KEY_ID": "legacy_r2",
            }
            path = root.parent / ".env"
            path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
            with patch.object(config, "_ROOT", root):
                app = create_app({"TESTING": True})
                self.assertEqual(database.current_db_env(), "tst")
                self.assertEqual(database._resolve_db_name("tst"), "dnatechy_kallah_tst")
                self.assertEqual(bucket_name(), "kallah-tst")
                self.assertEqual(os.environ["DB_USER"], "test_db")
                self.assertEqual(os.environ["KALLAH_DEVICE_TEST_ENABLED"], "true")
                self.assertEqual(app.test_client().get("/", headers={"X-Kallah-Env":"TST"}).status_code, 200)
                with self.assertRaises(RuntimeError):
                    database._resolve_db_name("prd")
                self.assertEqual(app.test_client().get("/", headers={"X-Kallah-Env":"prd"}).status_code, 409)
                self.assertEqual(app.test_client().get("/").status_code, 200)
                values["DB_USER_DEV"] = values["DB_USER_TST"]
                values["DB_PASSWORD_DEV"] = values["DB_PASSWORD_TST"]
                path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                config._load_hosted_settings(root, "tst")
                self.assertEqual(database._resolve_db_name("tst"), "dnatechy_kallah_tst")
                self.assertEqual(bucket_name(), "kallah-tst")
                for duplicate_key in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "APP_SECRET_KEY", "KALLAH_SQLITE_KEK_HEX", "KALLAH_LEASE_PRIVATE_KEY_HEX", "KALLAH_LICENSE_KEY_KEK_HEX"):
                    values[f"{duplicate_key}_PRD"] = values[f"{duplicate_key}_TST"]
                    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                    with self.assertRaisesRegex(RuntimeError, f"Shared isolated credential is not allowed: {duplicate_key}"):
                        config._load_hosted_settings(root, "tst")
                    values.pop(f"{duplicate_key}_PRD")

                values["DB_NAME_ISOLATED_TST"] = "dnatechy_kallah_isolated_test"
                path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                config._load_hosted_settings(root, "tst")
                self.assertEqual(database._resolve_db_name("tst"), "dnatechy_kallah_isolated_test")

                values["DB_NAME_ISOLATED_TST"] = "dnatechy_kallah_prd"
                path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                with self.assertRaisesRegex(RuntimeError, "assigned to another environment"):
                    config._load_hosted_settings(root, "tst")
                values.pop("DB_NAME_ISOLATED_TST")
                values["DB_DEFAULT_ENV"] = "tst"
                path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                with self.assertRaisesRegex(RuntimeError, "overlaps the legacy root default"):
                    config._load_hosted_settings(root, "tst")
                values.pop("DB_DEFAULT_ENV")

                values.pop("R2_ACCESS_KEY_ID_TST")
                path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
                with self.assertRaises(RuntimeError):
                    config._load_hosted_settings(root, "tst")

    def test_prd_is_pinned_and_preserves_explicit_auth_enable(self):
        from app.core import config, database
        from app.integrations.r2 import bucket_name
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder) / "api.kallah.in" / "prd"
            root.mkdir(parents=True)
            values = {
                "DB_NAME_PRD": "dnatechy_kallah_prd",
                "DB_USER_PRD": "prd_db",
                "DB_PASSWORD_PRD": "prd_db_password",
                "R2_BUCKET_PRD": "kallah",
                "R2_ACCESS_KEY_ID_PRD": "prd_r2_access",
                "R2_SECRET_ACCESS_KEY_PRD": "prd_r2_secret",
                "APP_SECRET_KEY_PRD": "p" * 32,
                "KALLAH_SQLITE_KEK_HEX_PRD": "44" * 32,
                "KALLAH_LEASE_PRIVATE_KEY_HEX_PRD": "55" * 32,
                "KALLAH_LICENSE_KEY_KEK_HEX_PRD": "66" * 32,
                "R2_ENDPOINT_URL": "https://test.invalid",
                "KALLAH_DEVICE_TEST_ENABLED": "true",
            }
            (root.parent / ".env").write_text(
                "".join(f"{key}={value}\n" for key, value in values.items())
            )
            with patch.object(config, "_ROOT", root):
                app = create_app({"TESTING": True})
                self.assertEqual(database.current_db_env(), "prd")
                self.assertEqual(database._resolve_db_name("prd"), "dnatechy_kallah_prd")
                self.assertEqual(bucket_name(), "kallah")
                self.assertEqual(os.environ["KALLAH_DEVICE_TEST_ENABLED"], "true")
                from app.modules.auth.service import require_test_mode
                require_test_mode()
                with patch.dict(os.environ, {"KALLAH_DEVICE_TEST_ENABLED": "false"}):
                    from app.core.errors import ApiError
                    with self.assertRaises(ApiError):
                        require_test_mode()
                self.assertEqual(app.test_client().get("/").status_code, 200)
                self.assertEqual(
                    app.test_client().get("/", headers={"X-Kallah-Env": "dev"}).status_code,
                    409,
                )
                # MySQL DB username/password sharing is an explicitly approved
                # temporary hosting arrangement; R2 credentials must remain isolated.
                values["R2_ACCESS_KEY_ID_DEV"] = values["R2_ACCESS_KEY_ID_PRD"]
                (root.parent / ".env").write_text(
                    "".join(f"{key}={value}\n" for key, value in values.items())
                )
                with self.assertRaisesRegex(RuntimeError, "Shared isolated credential is not allowed: R2_ACCESS_KEY_ID"):
                    config._load_hosted_settings(root, "prd")

    def test_route_marked_license_is_rejected_before_database_access(self):
        from app.core.config import license_key_prefix
        from app.modules.devices import service as devices

        from app.core import config
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "_ROOT", Path(folder) / "app-root"), \
                patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "tst"}, clear=True):
            self.assertEqual(license_key_prefix(), "LT")
            with patch.object(devices.auth, "require_test_mode"), patch.object(devices, "get_engine") as engine:
                response = create_app({"TESTING": True}).test_client().post(
                    "/api/v1/devices/activation-check",
                    json={"email": "test@example.invalid", "password": "test-password",
                          "platform": "android", "activation_key": "LD-ABCD-2345",
                          "installation_key": "DA-ABCD-2345"},
                )
                self.assertEqual(response.status_code, 409)
                engine.assert_not_called()

    def test_all_marked_licenses_match_only_their_own_mount(self):
        from app.core import config
        from app.core.config import hosted_environment_identity, license_key_environment, license_key_prefix
        from app.modules.devices import service as devices

        # Exercise the server-pinned identity without inheriting the actual DEV
        # Passenger root or its credentials from the machine running this suite.
        with tempfile.TemporaryDirectory() as folder, patch.object(
            config, "_ROOT", Path(folder) / "app-root"
        ):
            for sector, prefix in (("dev", "LD"), ("tst", "LT"), ("prd", "LP")):
                with self.subTest(sector=sector), patch.dict(
                    os.environ, {"KALLAH_DEPLOY_ENV": sector}, clear=True
                ):
                    self.assertEqual(license_key_prefix(), prefix)
                    self.assertEqual(license_key_environment(prefix + "-ABCD-2345"), sector)
                    self.assertIsNone(license_key_environment("LC-ABCD-2345"))
                    self.assertEqual(hosted_environment_identity()["api_base_url"], "https://api.kallah.in/" + sector)
                    client = create_app({"TESTING": True}).test_client()
                    for other in {"LD", "LT", "LP"} - {prefix}:
                        with patch.object(devices.auth, "require_test_mode"), patch.object(devices, "get_engine") as db:
                            response = client.post("/api/v1/devices/activation-check", json={
                                "email": "test@example.invalid", "password": "test-password",
                                "platform": "android", "activation_key": other + "-ABCD-2345",
                                "installation_key": "DA-ABCD-2345",
                            })
                            self.assertEqual(response.status_code, 409)
                            db.assert_not_called()

    def test_phase2_identity_comes_from_server_not_request(self):
        from app.core import config
        from app.core.config import hosted_environment_identity
        from app.modules.devices import service as devices
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "_ROOT", Path(folder) / "app-root"), \
                patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "tst"}, clear=True):
            app = create_app({"TESTING": True})
            client = app.test_client()
            expected = {"environment": "tst", "api_base_url": "https://api.kallah.in/tst"}
            with patch.object(devices, "activate", return_value={"validated": True}) as check:
                response = client.post("/api/v1/devices/activation-check", json={"environment": "prd"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["data"]["environment"], "tst")
                self.assertEqual(response.get_json()["data"]["api_base_url"], expected["api_base_url"])
                check.assert_called_once_with({"environment": "prd"}, check_only=True)
            with patch.object(devices, "activate", return_value={"activated": True}):
                response = client.post("/api/v1/devices/activate", json={})
                self.assertEqual(response.get_json()["data"]["environment"], "tst")
            self.assertEqual(client.get("/api/v1/health").get_json()["data"]["environment"], "tst")
            self.assertEqual(client.post("/api/v1/devices/activation-check", json={},
                headers={"X-Kallah-Env": "prd"}).status_code, 409)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(hosted_environment_identity(), {})




class LocalWindowsDevTests(unittest.TestCase):
    """No live resources: exercise local setup and DEV-only dispatch in fixtures."""

    @staticmethod
    def _module(name):
        import importlib.util
        from pathlib import Path
        import sys
        script = Path(__file__).resolve().parents[1] / "scripts" / "windows" / (name + ".py")
        spec = importlib.util.spec_from_file_location("test_" + name, script)
        module = importlib.util.module_from_spec(spec)
        saved = sys.path[:]
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = saved
        return module

    def test_local_router_mounts_dev_and_denies_other_paths(self):
        from werkzeug.test import Client
        from werkzeug.wrappers import Response
        local = self._module("local_dev")
        seen = []

        def fake(environ, start):
            seen.append((environ["SCRIPT_NAME"], environ["PATH_INFO"]))
            start("200 OK", [("Content-Type", "text/plain")])
            return [b"ok"]

        client = Client(local.dev_only_application(fake), Response)
        self.assertEqual(client.get("/dev/api/v1/health").status_code, 200)
        for path in ("/tst/api/v1/health", "/prd/api/v1/health",
                     "/api/v1/health", "/dev/.env", "/dev/app/core/config.py"):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(seen, [("/dev", "/api/v1/health")])

    def test_local_setup_preserves_settings_and_reuses_tls(self):
        import ipaddress
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from cryptography import x509
        local = self._module("setup_local_dev")
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            root = home / "api.kallah.in"
            root.mkdir()
            (root / ".vscode").mkdir()
            (root / ".vscode" / "settings.json").write_text(
                '{"editor.fontSize": 15}', encoding="utf-8")
            with patch.object(local, "ROOT", root), patch.object(Path, "home", return_value=home):
                ips = [ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("10.0.2.2")]
                local.setup_vscode()
                local.setup_vscode()
                local.setup_tls(ips)
                ca_path = home / ".kallah-private" / "local-dev-tls" / "ca.pem"
                first = ca_path.read_bytes()
                local.setup_tls(ips)
                self.assertEqual(first, ca_path.read_bytes())
                self.assertEqual(json.loads((root / ".vscode" / "settings.json").read_text())["editor.fontSize"], 15)
                launch = json.loads((root / ".vscode" / "launch.json").read_text())
                self.assertEqual(len(launch["configurations"]), 1)
                self.assertIn("\u0024{workspaceFolder}/dev/", launch["configurations"][0]["program"])
                cert = x509.load_pem_x509_certificate((ca_path.parent / "server.pem").read_bytes())
                sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                self.assertEqual(set(sans.get_values_for_type(x509.IPAddress)), set(ips))
                with self.assertRaises(RuntimeError):
                    local.setup_tls(ips + [ipaddress.ip_address("192.168.1.2")])
                self.assertEqual(first, ca_path.read_bytes())
                self.assertFalse((root / ".env").exists())



class LocalDevIsolationTests(unittest.TestCase):
    def test_local_identity_is_distinct_and_hosted_identity_unchanged(self):
        from unittest.mock import patch
        import os
        from app.core import config
        with patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "dev"}):
            with patch.object(config, "_LOCAL_DEV_SETTINGS", None):
                self.assertEqual(config.hosted_environment_identity()["api_base_url"],
                                 "https://api.kallah.in/dev")
            with patch.object(config, "_LOCAL_DEV_SETTINGS", {}):
                self.assertEqual(config.hosted_environment_identity(),
                    {"environment": "dev", "api_base_url": "https://local-dev.kallah.invalid/dev"})

    def test_local_configuration_accepts_only_loopback_or_rfc1918_host(self):
        from app.core import config
        for address in ("127.0.0.1", "192.168.1.13", "10.1.2.3", "172.16.1.10"):
            self.assertEqual(config.local_db_host(address), address)
        for address in ("orient.herosite.pro", "103.102.234.3", "0.0.0.0",
                        "127.0.0.2", "169.254.1.3", "100.64.1.2", "::1",
                        "192.168.1.0", "192.168.1.255", "224.1.2.3", "", None):
            with self.subTest(address=address), self.assertRaises(RuntimeError):
                config.local_db_host(address)
        with patch.object(config.os, "name", "nt"), patch.object(config, "_hosted_sector", return_value="dev"):
            with self.assertRaisesRegex(RuntimeError, "private LAN IPv4"):
                config.configure_local_dev({"KALLAH_LOCAL_DB_HOST": "orient.herosite.pro"})


    def test_local_config_reuses_only_dev_r2(self):
        from app.core import config
        values = {
            "KALLAH_LOCAL_DB_HOST": "127.0.0.1",
            "KALLAH_LOCAL_DB_NAME": "dnatechy_kallah",
            "KALLAH_LOCAL_DB_USER": "local_user",
            "KALLAH_LOCAL_DB_PASSWORD": "test-only-password",
            "KALLAH_LOCAL_APP_SECRET_KEY": "s" * 32,
            "KALLAH_LOCAL_KALLAH_SQLITE_KEK_HEX": "01" * 32,
            "KALLAH_LOCAL_KALLAH_LEASE_PRIVATE_KEY_HEX": "02" * 32,
            "KALLAH_LOCAL_KALLAH_LICENSE_KEY_KEK_HEX": "03" * 32,
            "KALLAH_LOCAL_KALLAH_ADMIN_CODE_SECRET_HEX": "04" * 32,
            "R2_BUCKET_DEV": "kallah-dev",
            "R2_ACCESS_KEY_ID_DEV": "dev-access",
            "R2_SECRET_ACCESS_KEY_DEV": "dev-secret",
            "R2_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "R2_BUCKET_TST": "kallah-tst",
            "R2_ACCESS_KEY_ID_TST": "tst-access",
            "R2_SECRET_ACCESS_KEY_TST": "tst-secret",
            "R2_BUCKET_PRD": "kallah",
            "R2_ACCESS_KEY_ID_PRD": "prd-access",
            "R2_SECRET_ACCESS_KEY_PRD": "prd-secret",
            "KALLAH_LOCAL_R2_BUCKET": "ignored-obsolete-bucket",
        }
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(config.os, "name", "nt"), \
                patch.object(config, "_hosted_sector", return_value="dev"), \
                patch.object(config, "_LOCAL_DEV_SETTINGS", None):
            config.configure_local_dev(values)
            selected = config._LOCAL_DEV_SETTINGS
            self.assertEqual(selected["DB_HOST"], "127.0.0.1")
            self.assertEqual(selected["R2_BUCKET"], "kallah-dev")
            self.assertEqual(selected["R2_ACCESS_KEY_ID"], "dev-access")
            self.assertEqual(selected["R2_SECRET_ACCESS_KEY"], "dev-secret")
            self.assertEqual(selected["R2_ENDPOINT_URL"], values["R2_ENDPOINT_URL"])
            self.assertFalse(config.local_db_tls_required())
            lan = {**values, "KALLAH_LOCAL_DB_HOST": "192.168.1.13"}
            config.configure_local_dev(lan)
            self.assertEqual(config._LOCAL_DEV_SETTINGS["DB_HOST"], "192.168.1.13")
            self.assertTrue(config.local_db_tls_required())
            config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "true"})
            self.assertFalse(config.local_db_tls_required())
            self.assertEqual(config._LOCAL_DEV_SETTINGS["R2_BUCKET"], "kallah-dev")
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "yes"})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "true",
                                            "KALLAH_LOCAL_DB_SSL_CA": "some-ca.pem"})
            for wrong in ("kallah", "kallah-tst", ""):
                with self.assertRaises(RuntimeError):
                    config.configure_local_dev({**values, "R2_BUCKET_DEV": wrong})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**values, "R2_ACCESS_KEY_ID_DEV": "tst-access"})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**values, "R2_SECRET_ACCESS_KEY_DEV": "prd-secret"})

    def test_shared_bucket_local_mutable_keys_isolated(self):
        from app.core import config
        from app.integrations import r2
        from app.modules.media_sync import service as media
        from app.modules.voice_models import service as voice
        session = {"tenant_id": 1, "branch_id": 2, "tenant_code": "T1",
                   "branch_code": "B2", "device_id": 3}
        with patch.object(config, "_LOCAL_DEV_SETTINGS", None):
            hosted_manifest = media._manifest_key(session)
            hosted_legacy = media._legacy_manifest_key(session)
            hosted_voice = voice._scope_prefix(session)
            hosted_branding = r2.branding_key(1, 2, "logo", "00000000-0000-0000-0000-000000000001")
        with patch.object(config, "_LOCAL_DEV_SETTINGS", {}):
            self.assertEqual(media._manifest_key(session), "local-dev/" + hosted_manifest)
            self.assertEqual(media._legacy_manifest_key(session), "local-dev/" + hosted_legacy)
            self.assertEqual(voice._scope_prefix(session), "local-dev/" + hosted_voice)
            self.assertEqual(r2.branding_key(1, 2, "logo", "00000000-0000-0000-0000-000000000001"),
                             "local-dev/" + hosted_branding)
            with patch.object(media, "get_r2_client", return_value=FakeR2()), \
                    patch.object(media, "bucket_name", return_value="kallah-dev"):
                from app.core.errors import ApiError
                with self.assertRaises(ApiError):
                    media.create_download_url(session, {"object_key": hosted_manifest})
                shared = media.create_download_url(session, {"object_key": "catalog/products/example.webp"})
                self.assertTrue(shared["available"])
            with patch.object(voice, "get_r2_client", return_value=FakeR2()) as client, \
                    patch.object(voice, "bucket_name", return_value="kallah-dev"):
                result = voice.create_upload_url(session, {"kind": "model", "filename": "latest.json",
                                                           "size_bytes": 100})
                self.assertEqual(result["object_key"], "local-dev/" + hosted_voice + "/models/latest.json")
                self.assertEqual(client.return_value.signed[0][1]["Bucket"], "kallah-dev")

class ReceiptFontMediaTests(unittest.TestCase):
    """Fake R2 only; bounded SFNT fixture exercises the server wire validator.

    Real font glyph loading and independent-device file transfer are covered by
    the companion POS tests using the six licensed receipt font assets.
    """

    @staticmethod
    def font_bytes(tamil=True):
        import struct
        codes = (0x0b85, 0x0ba4, 0x0bbf, 0x0bcd) if tamil else (65, 66)
        groups = b"".join(struct.pack(">III", code, code, index + 1) for index, code in enumerate(codes))
        cmap = struct.pack(">HHHHI", 0, 1, 3, 10, 12) + struct.pack(">HHIII", 12, 0, 16 + len(groups), 0, len(codes)) + groups
        tables = [(b"head", bytes(54)), (b"maxp", bytes(6)), (b"name", bytes(6)),
                  (b"glyf", bytes(20)), (b"cmap", cmap)]
        offset = 12 + len(tables) * 16
        directory, payload = bytearray(), bytearray()
        for tag, value in tables:
            directory.extend(struct.pack(">4sIII", tag, 0, offset, len(value)))
            padded = value + bytes((-len(value)) % 4)
            payload.extend(padded)
            offset += len(padded)
        return struct.pack(">4sHHHH", b"\x00\x01\x00\x00", len(tables), 0, 0, 0) + directory + payload

    def setUp(self):
        import hashlib
        from app.core import config
        from app.modules.media_sync import service as media
        self.media = media
        self.font = self.font_bytes()
        self.sha = hashlib.sha256(self.font).hexdigest()
        self.session = {"tenant_id": 1, "branch_id": 2, "tenant_code": "T1", "branch_code": "B2",
                        "device_id": 3, "user_id": 4, "role_code": "owner"}
        self.objects = {}
        self.signed = []
        owner = self

        class R2:
            def head_object(self, *, Bucket, Key):
                if Key not in owner.objects:
                    raise ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
                return {"ContentLength": len(owner.objects[Key])}

            def get_object(self, *, Bucket, Key):
                if Key not in owner.objects:
                    raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
                value = owner.objects[Key]
                return {"Body": io.BytesIO(value), "ETag": hashlib.md5(value).hexdigest()}

            def put_object(self, *, Bucket, Key, Body, ContentType, **kwargs):
                owner.objects[Key] = bytes(Body)
                return {}

            def generate_presigned_url(self, method, *, Params, ExpiresIn):
                owner.signed.append((method, Params))
                return "https://r2.test/" + Params["Key"]

        self.r2 = R2()
        for patcher in (patch.object(config, "_LOCAL_DEV_SETTINGS", None),
                        patch.object(media, "get_r2_client", return_value=self.r2),
                        patch.object(media, "bucket_name", return_value="kallah-dev")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def payload(self, **changes):
        return {"entity_kind": "receipt_font", "entity_uid": "font-version-1",
                "entity_name": "Tamil Font", "sha256": self.sha,
                "extension": "ttf", "size_bytes": len(self.font), **changes}

    def publish(self):
        upload = self.media.create_upload_url(self.session, self.payload())
        key = upload["object_key"]
        self.objects[key] = self.font
        entry = {"entity_kind": "receipt_font", "entity_uid": "font-version-1", "entity_name": "Tamil Font",
                 "active_sha256": self.sha, "extension": "ttf", "object_key": key, "updated_at_ms": 1000}
        self.media.upsert_manifest(self.session, {"entries": [entry]})
        return entry

    def test_owner_font_upload_uses_font_mime_scoped_key_and_full_hash(self):
        result = self.media.create_upload_url(self.session, self.payload())
        self.assertEqual(result["content_type"], "font/ttf")
        self.assertIn("tenants/T1-B2/media/receipt_font/DEV-3/", result["object_key"])
        self.assertTrue(result["object_key"].endswith(self.sha + ".ttf"))
        self.assertEqual(self.signed[0][1]["Bucket"], "kallah-dev")
        self.assertEqual(self.signed[0][1]["ContentType"], "font/ttf")

    def test_font_upload_rejects_staff_mixed_media_extensions_and_oversize(self):
        from app.core.errors import ApiError
        with patch("app.core.database.get_engine"), patch("app.core.business_access.load_business_policy", return_value=(None, None, {})), self.assertRaises(ApiError) as denied:
            self.media.create_upload_url({**self.session, "role_code": "cashier"}, self.payload())
        self.assertEqual(denied.exception.status, 403)
        for changes in ({"extension": "png"}, {"entity_kind": "branch"},
                        {"size_bytes": self.media.MAX_FONT_BYTES + 1}, {"size_bytes": True}):
            with self.assertRaises(ApiError):
                self.media.create_upload_url(self.session, self.payload(**changes))
        image = self.media.create_upload_url(self.session, self.payload(entity_kind="branch", extension="png"))
        self.assertEqual(image["content_type"], "image/png")

    def test_fonts_are_opt_in_for_old_clients_and_readable_by_same_branch_devices(self):
        entry = self.publish()
        self.assertEqual(self.media.get_manifest(self.session)["entries"], [])
        other = {**self.session, "device_id": 9, "role_code": "cashier"}
        self.assertEqual(self.media.get_manifest(other, include_receipt_fonts=True)["entries"][0]["active_sha256"], self.sha)
        self.assertTrue(self.media.create_download_url(other, {"object_key": entry["object_key"]})["available"])
        self.assertEqual(self.media.get_manifest(other, since_ms=10**20, include_receipt_fonts=True)["entries"], [])

    def test_other_branches_cannot_read_or_publish_font_objects(self):
        from app.core.errors import ApiError
        entry = self.publish()
        other = {**self.session, "branch_id": 3, "branch_code": "B3"}
        self.assertEqual(self.media.get_manifest(other, include_receipt_fonts=True)["entries"], [])
        with self.assertRaises(ApiError) as denied:
            self.media.create_download_url(other, {"object_key": entry["object_key"]})
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(ApiError):
            self.media.upsert_manifest(other, {"entries": [entry]})

    def test_corrupt_font_or_hash_is_never_published(self):
        from app.core.errors import ApiError
        entry = self.publish()
        self.objects[entry["object_key"]] = b"bad" + self.font[3:]
        with self.assertRaises(ApiError) as invalid:
            self.media.upsert_manifest(self.session, {"entries": [entry]})
        self.assertEqual(invalid.exception.code, "INVALID_FONT")
        import hashlib
        bad = self.font_bytes(tamil=False)
        self.objects[entry["object_key"]] = bad
        with self.assertRaises(ApiError):
            self.media.upsert_manifest(self.session, {"entries": [{**entry, "active_sha256": hashlib.sha256(bad).hexdigest()}]})

    def test_bounded_table_validator_rejects_bad_offsets_and_wrong_extension(self):
        import struct
        from app.core.errors import ApiError
        invalid = bytearray(self.font)
        struct.pack_into(">I", invalid, 20, len(invalid) + 10)
        for data, extension in ((invalid, "ttf"), (self.font, "otf"), (b"bad", "ttf")):
            with self.assertRaises(ApiError):
                self.media._validate_font_bytes(data, extension)

    def test_authenticated_manifest_route_passes_capability_opt_in(self):
        from flask import Flask, g
        from app.modules.media_sync.routes import media_manifest_get
        app = Flask("receipt-font-test")
        for query, expected in (("", False), ("?include_receipt_fonts=1", True)):
            with app.test_request_context("/api/v1/media/manifest" + query):
                g.auth_session = self.session
                with patch.object(self.media, "get_manifest", return_value={"entries": []}) as read:
                    media_manifest_get.__wrapped__()
                    self.assertEqual(read.call_args.kwargs["include_receipt_fonts"], expected)

    def test_route_marked_license_is_rejected_before_database_access(self):
        from app.core.config import license_key_prefix
        from app.modules.devices import service as devices

        from app.core import config
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "_ROOT", Path(folder) / "app-root"), \
                patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "tst"}, clear=True):
            self.assertEqual(license_key_prefix(), "LT")
            with patch.object(devices.auth, "require_test_mode"), patch.object(devices, "get_engine") as engine:
                response = create_app({"TESTING": True}).test_client().post(
                    "/api/v1/devices/activation-check",
                    json={"email": "test@example.invalid", "password": "test-password",
                          "platform": "android", "activation_key": "LD-ABCD-2345",
                          "installation_key": "DA-ABCD-2345"},
                )
                self.assertEqual(response.status_code, 409)
                engine.assert_not_called()

    def test_all_marked_licenses_match_only_their_own_mount(self):
        from app.core import config
        from app.core.config import hosted_environment_identity, license_key_environment, license_key_prefix
        from app.modules.devices import service as devices

        # Exercise the server-pinned identity without inheriting the actual DEV
        # Passenger root or its credentials from the machine running this suite.
        with tempfile.TemporaryDirectory() as folder, patch.object(
            config, "_ROOT", Path(folder) / "app-root"
        ):
            for sector, prefix in (("dev", "LD"), ("tst", "LT"), ("prd", "LP")):
                with self.subTest(sector=sector), patch.dict(
                    os.environ, {"KALLAH_DEPLOY_ENV": sector}, clear=True
                ):
                    self.assertEqual(license_key_prefix(), prefix)
                    self.assertEqual(license_key_environment(prefix + "-ABCD-2345"), sector)
                    self.assertIsNone(license_key_environment("LC-ABCD-2345"))
                    self.assertEqual(hosted_environment_identity()["api_base_url"], "https://api.kallah.in/" + sector)
                    client = create_app({"TESTING": True}).test_client()
                    for other in {"LD", "LT", "LP"} - {prefix}:
                        with patch.object(devices.auth, "require_test_mode"), patch.object(devices, "get_engine") as db:
                            response = client.post("/api/v1/devices/activation-check", json={
                                "email": "test@example.invalid", "password": "test-password",
                                "platform": "android", "activation_key": other + "-ABCD-2345",
                                "installation_key": "DA-ABCD-2345",
                            })
                            self.assertEqual(response.status_code, 409)
                            db.assert_not_called()

    def test_phase2_identity_comes_from_server_not_request(self):
        from app.core import config
        from app.core.config import hosted_environment_identity
        from app.modules.devices import service as devices
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "_ROOT", Path(folder) / "app-root"), \
                patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "tst"}, clear=True):
            app = create_app({"TESTING": True})
            client = app.test_client()
            expected = {"environment": "tst", "api_base_url": "https://api.kallah.in/tst"}
            with patch.object(devices, "activate", return_value={"validated": True}) as check:
                response = client.post("/api/v1/devices/activation-check", json={"environment": "prd"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["data"]["environment"], "tst")
                self.assertEqual(response.get_json()["data"]["api_base_url"], expected["api_base_url"])
                check.assert_called_once_with({"environment": "prd"}, check_only=True)
            with patch.object(devices, "activate", return_value={"activated": True}):
                response = client.post("/api/v1/devices/activate", json={})
                self.assertEqual(response.get_json()["data"]["environment"], "tst")
            self.assertEqual(client.get("/api/v1/health").get_json()["data"]["environment"], "tst")
            self.assertEqual(client.post("/api/v1/devices/activation-check", json={},
                headers={"X-Kallah-Env": "prd"}).status_code, 409)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(hosted_environment_identity(), {})




class LocalWindowsDevTests(unittest.TestCase):
    """No live resources: exercise local setup and DEV-only dispatch in fixtures."""

    @staticmethod
    def _module(name):
        import importlib.util
        from pathlib import Path
        import sys
        script = Path(__file__).resolve().parents[1] / "scripts" / "windows" / (name + ".py")
        spec = importlib.util.spec_from_file_location("test_" + name, script)
        module = importlib.util.module_from_spec(spec)
        saved = sys.path[:]
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = saved
        return module

    def test_local_router_mounts_dev_and_denies_other_paths(self):
        from werkzeug.test import Client
        from werkzeug.wrappers import Response
        local = self._module("local_dev")
        seen = []

        def fake(environ, start):
            seen.append((environ["SCRIPT_NAME"], environ["PATH_INFO"]))
            start("200 OK", [("Content-Type", "text/plain")])
            return [b"ok"]

        client = Client(local.dev_only_application(fake), Response)
        self.assertEqual(client.get("/dev/api/v1/health").status_code, 200)
        for path in ("/tst/api/v1/health", "/prd/api/v1/health",
                     "/api/v1/health", "/dev/.env", "/dev/app/core/config.py"):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(seen, [("/dev", "/api/v1/health")])

    def test_local_setup_preserves_settings_and_reuses_tls(self):
        import ipaddress
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from cryptography import x509
        local = self._module("setup_local_dev")
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            root = home / "api.kallah.in"
            root.mkdir()
            (root / ".vscode").mkdir()
            (root / ".vscode" / "settings.json").write_text(
                '{"editor.fontSize": 15}', encoding="utf-8")
            with patch.object(local, "ROOT", root), patch.object(Path, "home", return_value=home):
                ips = [ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("10.0.2.2")]
                local.setup_vscode()
                local.setup_vscode()
                local.setup_tls(ips)
                ca_path = home / ".kallah-private" / "local-dev-tls" / "ca.pem"
                first = ca_path.read_bytes()
                local.setup_tls(ips)
                self.assertEqual(first, ca_path.read_bytes())
                self.assertEqual(json.loads((root / ".vscode" / "settings.json").read_text())["editor.fontSize"], 15)
                launch = json.loads((root / ".vscode" / "launch.json").read_text())
                self.assertEqual(len(launch["configurations"]), 1)
                self.assertIn("\u0024{workspaceFolder}/dev/", launch["configurations"][0]["program"])
                cert = x509.load_pem_x509_certificate((ca_path.parent / "server.pem").read_bytes())
                sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                self.assertEqual(set(sans.get_values_for_type(x509.IPAddress)), set(ips))
                with self.assertRaises(RuntimeError):
                    local.setup_tls(ips + [ipaddress.ip_address("192.168.1.2")])
                self.assertEqual(first, ca_path.read_bytes())
                self.assertFalse((root / ".env").exists())



class LocalDevIsolationTests(unittest.TestCase):
    def test_local_identity_is_distinct_and_hosted_identity_unchanged(self):
        from unittest.mock import patch
        import os
        from app.core import config
        with patch.dict(os.environ, {"KALLAH_DEPLOY_ENV": "dev"}):
            with patch.object(config, "_LOCAL_DEV_SETTINGS", None):
                self.assertEqual(config.hosted_environment_identity()["api_base_url"],
                                 "https://api.kallah.in/dev")
            with patch.object(config, "_LOCAL_DEV_SETTINGS", {}):
                self.assertEqual(config.hosted_environment_identity(),
                    {"environment": "dev", "api_base_url": "https://local-dev.kallah.invalid/dev"})

    @patch.dict(os.environ, KALLAH_DEPLOY_ENV="dev")
    def test_local_configuration_accepts_only_loopback_or_rfc1918_host(self):
        from app.core import config
        for address in ("127.0.0.1", "192.168.1.13", "10.1.2.3", "172.16.1.10"):
            self.assertEqual(config.local_db_host(address), address)
        for address in ("orient.herosite.pro", "103.102.234.3", "0.0.0.0",
                        "127.0.0.2", "169.254.1.3", "100.64.1.2", "::1",
                        "192.168.1.0", "192.168.1.255", "224.1.2.3", "", None):
            with self.subTest(address=address), self.assertRaises(RuntimeError):
                config.local_db_host(address)
        with patch.object(config.os, "name", "nt"), patch.object(config, "_hosted_sector", return_value="dev"):
            with self.assertRaisesRegex(RuntimeError, "private LAN IPv4"):
                config.configure_local_dev({"KALLAH_LOCAL_DB_HOST": "orient.herosite.pro"})


    def test_local_config_reuses_only_dev_r2(self):
        from app.core import config
        values = {
            "KALLAH_LOCAL_DB_HOST": "127.0.0.1",
            "KALLAH_LOCAL_DB_NAME": "dnatechy_kallah",
            "KALLAH_LOCAL_DB_USER": "local_user",
            "KALLAH_LOCAL_DB_PASSWORD": "test-only-password",
            "KALLAH_LOCAL_APP_SECRET_KEY": "s" * 32,
            "KALLAH_LOCAL_KALLAH_SQLITE_KEK_HEX": "01" * 32,
            "KALLAH_LOCAL_KALLAH_LEASE_PRIVATE_KEY_HEX": "02" * 32,
            "KALLAH_LOCAL_KALLAH_LICENSE_KEY_KEK_HEX": "03" * 32,
            "KALLAH_LOCAL_KALLAH_ADMIN_CODE_SECRET_HEX": "04" * 32,
            "R2_BUCKET_DEV": "kallah-dev",
            "R2_ACCESS_KEY_ID_DEV": "dev-access",
            "R2_SECRET_ACCESS_KEY_DEV": "dev-secret",
            "R2_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "R2_BUCKET_TST": "kallah-tst",
            "R2_ACCESS_KEY_ID_TST": "tst-access",
            "R2_SECRET_ACCESS_KEY_TST": "tst-secret",
            "R2_BUCKET_PRD": "kallah",
            "R2_ACCESS_KEY_ID_PRD": "prd-access",
            "R2_SECRET_ACCESS_KEY_PRD": "prd-secret",
            "KALLAH_LOCAL_R2_BUCKET": "ignored-obsolete-bucket",
        }
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(config.os, "name", "nt"), \
                patch.object(config, "_hosted_sector", return_value="dev"), \
                patch.object(config, "_LOCAL_DEV_SETTINGS", None):
            config.configure_local_dev(values)
            selected = config._LOCAL_DEV_SETTINGS
            self.assertEqual(selected["DB_HOST"], "127.0.0.1")
            self.assertEqual(selected["R2_BUCKET"], "kallah-dev")
            self.assertEqual(selected["R2_ACCESS_KEY_ID"], "dev-access")
            self.assertEqual(selected["R2_SECRET_ACCESS_KEY"], "dev-secret")
            self.assertEqual(selected["R2_ENDPOINT_URL"], values["R2_ENDPOINT_URL"])
            self.assertFalse(config.local_db_tls_required())
            lan = {**values, "KALLAH_LOCAL_DB_HOST": "192.168.1.13"}
            config.configure_local_dev(lan)
            self.assertEqual(config._LOCAL_DEV_SETTINGS["DB_HOST"], "192.168.1.13")
            self.assertTrue(config.local_db_tls_required())
            config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "true"})
            self.assertFalse(config.local_db_tls_required())
            self.assertEqual(config._LOCAL_DEV_SETTINGS["R2_BUCKET"], "kallah-dev")
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "yes"})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**lan, "KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN": "true",
                                            "KALLAH_LOCAL_DB_SSL_CA": "some-ca.pem"})
            for wrong in ("kallah", "kallah-tst", ""):
                with self.assertRaises(RuntimeError):
                    config.configure_local_dev({**values, "R2_BUCKET_DEV": wrong})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**values, "R2_ACCESS_KEY_ID_DEV": "tst-access"})
            with self.assertRaises(RuntimeError):
                config.configure_local_dev({**values, "R2_SECRET_ACCESS_KEY_DEV": "prd-secret"})

    def test_shared_bucket_local_mutable_keys_isolated(self):
        from app.core import config
        from app.integrations import r2
        from app.modules.media_sync import service as media
        from app.modules.voice_models import service as voice
        session = {"tenant_id": 1, "branch_id": 2, "tenant_code": "T1",
                   "branch_code": "B2", "device_id": 3}
        with patch.object(config, "_LOCAL_DEV_SETTINGS", None):
            hosted_manifest = media._manifest_key(session)
            hosted_legacy = media._legacy_manifest_key(session)
            hosted_voice = voice._scope_prefix(session)
            hosted_branding = r2.branding_key(1, 2, "logo", "00000000-0000-0000-0000-000000000001")
        with patch.object(config, "_LOCAL_DEV_SETTINGS", {}):
            self.assertEqual(media._manifest_key(session), "local-dev/" + hosted_manifest)
            self.assertEqual(media._legacy_manifest_key(session), "local-dev/" + hosted_legacy)
            self.assertEqual(voice._scope_prefix(session), "local-dev/" + hosted_voice)
            self.assertEqual(r2.branding_key(1, 2, "logo", "00000000-0000-0000-0000-000000000001"),
                             "local-dev/" + hosted_branding)
            with patch.object(media, "get_r2_client", return_value=FakeR2()), \
                    patch.object(media, "bucket_name", return_value="kallah-dev"):
                from app.core.errors import ApiError
                with self.assertRaises(ApiError):
                    media.create_download_url(session, {"object_key": hosted_manifest})
                shared = media.create_download_url(session, {"object_key": "catalog/products/example.webp"})
                self.assertTrue(shared["available"])
            with patch.object(voice, "get_r2_client", return_value=FakeR2()) as client, \
                    patch.object(voice, "bucket_name", return_value="kallah-dev"):
                result = voice.create_upload_url(session, {"kind": "model", "filename": "latest.json",
                                                           "size_bytes": 100})
                self.assertEqual(result["object_key"], "local-dev/" + hosted_voice + "/models/latest.json")
                self.assertEqual(client.return_value.signed[0][1]["Bucket"], "kallah-dev")

if __name__ == "__main__":
    unittest.main()

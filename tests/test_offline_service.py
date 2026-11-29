"""Offline regression tests for the HomeWizard to Victron DBus adapter.

The tests replace Victron's DBus and GLib bindings with small in-memory fakes.
They never connect to a GX device, meter, inverter, or ESS.
"""

import configparser
import importlib.util
import json
import logging
import os
import pathlib
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]


class FakeDbusService:
    """Keep registered DBus paths in memory and reject writes to unknown ones."""

    instances = []

    def __init__(self, name):
        self.name = name
        self.values = {}
        self.instances.append(self)

    def add_path(self, path, value, **kwargs):
        self.values[path] = value

    def __getitem__(self, path):
        return self.values[path]

    def __setitem__(self, path, value):
        if path not in self.values:
            raise KeyError(path)
        self.values[path] = value


class FakeGLib:
    @staticmethod
    def timeout_add(*args, **kwargs):
        return 1

    @staticmethod
    def idle_add(callback, *args):
        return callback(*args)


def load_service_module():
    """Import the production module without requiring Venus OS libraries."""
    gi = types.ModuleType("gi")
    gi_repository = types.ModuleType("gi.repository")
    gi_repository.GLib = FakeGLib
    gi.repository = gi_repository
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = gi_repository

    vedbus = types.ModuleType("vedbus")
    vedbus.VeDbusService = FakeDbusService
    sys.modules["vedbus"] = vedbus

    module_name = "dbus_home_wizzard_energy_p1_under_test"
    source_path = pathlib.Path(
        os.environ.get("P1_SOURCE_PATH", ROOT / "dbus-home-wizzard-energy-p1.py")
    )
    spec = importlib.util.spec_from_file_location(module_name, source_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


SERVICE_MODULE = load_service_module()


def make_config(phases="1"):
    config = configparser.ConfigParser()
    config.read_string(
        """[DEFAULT]
AccessType = OnPremise
SignOfLifeLog = 1
CustomName = Test meter
DeviceInstance = 40
Role = grid
Position = 0
Phases = {phases}
LogLevel = ERROR

[ONPREMISE]
Host = 127.0.0.1
""".format(phases=phases)
    )
    return config


def paths():
    return {
        path: {"initial": None, "textformat": lambda _path, value: str(value)}
        for path in (
            "/Ac/Energy/Forward",
            "/Ac/Energy/Reverse",
            "/Ac/Power",
            "/Ac/Current",
            "/Ac/Voltage",
            "/Ac/L1/Voltage",
            "/Ac/L2/Voltage",
            "/Ac/L3/Voltage",
            "/Ac/L1/Current",
            "/Ac/L2/Current",
            "/Ac/L3/Current",
            "/Ac/L1/Power",
            "/Ac/L2/Power",
            "/Ac/L3/Power",
            "/Ac/L1/Energy/Forward",
            "/Ac/L1/Energy/Reverse",
        )
    }


def sample_data():
    sample = (ROOT / "docs/home-wizzard-energy-p1.json").read_text()
    json_text = "\n".join(line for line in sample.splitlines() if not line.lstrip().startswith("//"))
    return json.loads(json_text)


class OfflineServiceTests(unittest.TestCase):
    def setUp(self):
        FakeDbusService.instances.clear()
        self.config = make_config()
        self.meter_data = sample_data()
        self.config_patch = mock.patch.object(
            SERVICE_MODULE.DbusHomeWizardEnergyP1Service,
            "_getConfig",
            return_value=self.config,
        )
        self.get_config_mock = self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.addCleanup(logging.disable, logging.NOTSET)
        logging.disable(logging.CRITICAL)

    def make_service(self):
        service = SERVICE_MODULE.DbusHomeWizardEnergyP1Service(paths())
        return service, FakeDbusService.instances[-1]

    def make_v2_service(self, phases='1'):
        token_file = tempfile.NamedTemporaryFile(mode='w', delete=False)
        token_file.write('0123456789ABCDEF0123456789ABCDEF\n')
        token_file.close()
        self.addCleanup(pathlib.Path(token_file.name).unlink, missing_ok=True)
        self.config['DEFAULT']['ApiVersion'] = '2'
        self.config['DEFAULT']['Phases'] = phases
        self.config['DEFAULT']['ApiTokenFile'] = token_file.name
        service = SERVICE_MODULE.DbusHomeWizardEnergyP1Service(paths())
        return service, FakeDbusService.instances[-1]

    def test_single_phase_update_only_writes_registered_paths(self):
        service, dbus = self.make_service()

        service._update(self.meter_data)

        self.assertGreater(service._lastUpdate, 0)
        self.assertEqual(dbus["/Ac/Power"], self.meter_data["active_power_w"])
        self.assertEqual(dbus["/Connected"], 1)

    def test_energy_totals_remain_in_kwh(self):
        service, dbus = self.make_service()

        service._update(self.meter_data)

        self.assertEqual(
            dbus["/Ac/Energy/Forward"], self.meter_data["total_power_import_kwh"]
        )
        self.assertEqual(
            dbus["/Ac/Energy/Reverse"], self.meter_data["total_power_export_kwh"]
        )

    def test_meter_disconnect_marks_readings_unavailable(self):
        service, dbus = self.make_service()
        service._update(self.meter_data)
        service._setUnavailable(
            SERVICE_MODULE.requests.exceptions.ConnectionError("simulated offline meter")
        )

        self.assertIsNone(dbus["/Ac/Power"])
        self.assertIsNone(dbus["/Ac/L1/Power"])
        self.assertEqual(dbus["/Connected"], 0)

    def test_service_can_start_while_meter_is_unavailable(self):
        with mock.patch.object(
            SERVICE_MODULE.DbusHomeWizardEnergyP1Service,
            "_getP1Data",
            side_effect=SERVICE_MODULE.requests.exceptions.ConnectionError(
                "simulated offline meter"
            ),
        ) as get_data:
            service = SERVICE_MODULE.DbusHomeWizardEnergyP1Service(paths())
            get_data.assert_not_called()

        self.assertIsNotNone(service)
        dbus = FakeDbusService.instances[-1]
        self.assertEqual(dbus["/Serial"], "unknown")
        service._update(self.meter_data)
        self.assertEqual(dbus["/Serial"], self.meter_data["unique_id"])
        self.assertEqual(dbus["/Connected"], 1)

    def test_config_is_read_once_and_cached_for_updates(self):
        service, _dbus = self.make_service()

        service._update(self.meter_data)

        self.assertEqual(self.get_config_mock.call_count, 1)

    def test_invalid_phase_configuration_fails_at_startup(self):
        self.config['DEFAULT']['Phases'] = '2'

        with self.assertRaisesRegex(ValueError, "Phases must be '1' or '3'"):
            self.make_service()

    def test_v2_request_uses_https_bearer_token_and_version_header(self):
        service, _dbus = self.make_v2_service()
        response = mock.Mock()
        response.json.return_value = {
            'unique_id': '4D455445522D4944',
            'power_w': -20,
            'power_l1_w': -20,
            'energy_import_t1_kwh': 10,
            'energy_import_t2_kwh': 20,
            'energy_export_t1_kwh': 2,
        }
        with mock.patch.object(service._apiSession, 'get', return_value=response) as get:
            data = service._getP1Data()

        self.assertEqual(data['unique_id'], 'METER-ID')
        self.assertEqual(data['total_power_import_kwh'], 30)
        self.assertEqual(data['total_power_export_kwh'], 2)
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], 'https://127.0.0.1/api/measurement')
        self.assertEqual(
            kwargs['headers'],
            {
                'Authorization': 'Bearer 0123456789ABCDEF0123456789ABCDEF',
                'X-Api-Version': '2',
            },
        )
        self.assertTrue(kwargs['verify'].endswith('homewizard-ca.pem'))

    def test_v2_optional_measurements_update_without_missing_key_errors(self):
        service, dbus = self.make_v2_service(phases='3')

        meter_data = service._normalizeV2Data(
            {
                'unique_id': '4D455445522D4944',
                'power_w': -8,
                'energy_import_kwh': 10,
                'energy_export_kwh': 2,
            }
        )
        service._update(meter_data)

        self.assertEqual(dbus['/Connected'], 1)
        self.assertIsNone(dbus['/Ac/L1/Voltage'])

    def test_v2_configuration_requires_a_token_file(self):
        self.config['DEFAULT']['ApiVersion'] = '2'
        self.config['DEFAULT']['ApiTokenFile'] = '/does/not/exist'

        with self.assertRaisesRegex(ValueError, 'Cannot read HomeWizard API token file'):
            self.make_service()

    def test_unsupported_api_version_fails_at_startup(self):
        self.config['DEFAULT']['ApiVersion'] = '3'

        with self.assertRaisesRegex(ValueError, "ApiVersion must be '1' or '2'"):
            self.make_service()

    def test_slow_meter_request_runs_on_background_thread(self):
        service, dbus = self.make_service()
        request_started = threading.Event()
        release_request = threading.Event()

        def slow_request():
            request_started.set()
            release_request.wait(1)
            return self.meter_data

        idle_calls = []
        service._getP1Data = slow_request
        with mock.patch.object(
            SERVICE_MODULE.gobject,
            "idle_add",
            side_effect=lambda callback, *args: idle_calls.append((callback, args)),
        ):
            service.start_polling()
            self.assertTrue(request_started.wait(1))
            # The test thread can still read DBus while the meter request is blocked.
            self.assertEqual(dbus["/Connected"], 0)
            release_request.set()
            service._stopPolling.set()
            service._pollThread.join(1)

        self.assertTrue(idle_calls)


if __name__ == "__main__":
    unittest.main()

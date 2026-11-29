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
            SERVICE_MODULE.DbusHomeWizzardEnergyP1Service,
            "_getConfig",
            return_value=self.config,
        )
        self.data_patch = mock.patch.object(
            SERVICE_MODULE.DbusHomeWizzardEnergyP1Service,
            "_getP1Data",
            return_value=self.meter_data,
        )
        self.config_patch.start()
        self.data_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.addCleanup(self.data_patch.stop)
        self.addCleanup(logging.disable, logging.NOTSET)
        logging.disable(logging.CRITICAL)

    def make_service(self):
        service = SERVICE_MODULE.DbusHomeWizzardEnergyP1Service(paths())
        return service, FakeDbusService.instances[-1]

    def test_single_phase_update_only_writes_registered_paths(self):
        service, dbus = self.make_service()

        service._update()

        self.assertGreater(service._lastUpdate, 0)
        self.assertEqual(dbus["/Ac/Power"], self.meter_data["active_power_w"])
        self.assertEqual(dbus["/Connected"], 1)

    def test_energy_totals_remain_in_kwh(self):
        service, dbus = self.make_service()

        service._update()

        self.assertEqual(
            dbus["/Ac/Energy/Forward"], self.meter_data["total_power_import_kwh"]
        )
        self.assertEqual(
            dbus["/Ac/Energy/Reverse"], self.meter_data["total_power_export_kwh"]
        )

    def test_meter_disconnect_marks_readings_unavailable(self):
        service, dbus = self.make_service()
        with mock.patch.object(
            service,
            "_getP1Data",
            side_effect=SERVICE_MODULE.requests.exceptions.ConnectionError(
                "simulated offline meter"
            ),
        ):
            service._update()

        self.assertIsNone(dbus["/Ac/Power"])
        self.assertIsNone(dbus["/Ac/L1/Power"])
        self.assertEqual(dbus["/Connected"], 0)

    def test_service_can_start_while_meter_is_unavailable(self):
        with mock.patch.object(
            SERVICE_MODULE.DbusHomeWizzardEnergyP1Service,
            "_getP1Data",
            side_effect=SERVICE_MODULE.requests.exceptions.ConnectionError(
                "simulated offline meter"
            ),
        ):
            service = SERVICE_MODULE.DbusHomeWizzardEnergyP1Service(paths())

        self.assertIsNotNone(service)
        dbus = FakeDbusService.instances[-1]
        self.assertEqual(dbus["/Serial"], "unknown")
        service._update()
        self.assertEqual(dbus["/Serial"], self.meter_data["unique_id"])
        self.assertEqual(dbus["/Connected"], 1)


if __name__ == "__main__":
    unittest.main()

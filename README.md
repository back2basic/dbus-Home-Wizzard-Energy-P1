# dbus-HomeWizard-Energy-P1

An unofficial integration that publishes HomeWizard Energy P1 meter readings to Victron Venus OS over D-Bus. The GitHub repository and install directory retain their existing `Wizzard` spelling for compatibility.

## How it works

The service reads the meter's local REST endpoint, `http://<meter-host>/api/v1/data`, and publishes the readings as a Victron grid meter or PV inverter service. HTTP polling runs in a background thread so a slow meter response does not block the Venus OS GLib/DBus event loop.

Configure the installation as one phase or three phase in `config.ini`. The meter's cumulative import/export values are already in kWh and are published in those units.

## Requirements

- A Victron GX device running Venus OS.
- A HomeWizard Energy P1 meter reachable from the GX device over the local network.
- The meter's local API enabled and returning data at `/api/v1/data`.

## Install

On the GX device, download and unpack the repository, then edit `config.ini` to set the meter address and phase count before installing. Run these commands as root:

```sh
cd /data
wget -O main.zip https://github.com/back2basic/dbus-Home-Wizzard-Energy-P1/archive/refs/heads/main.zip
unzip main.zip
mv dbus-Home-Wizzard-Energy-P1-main dbus-Home-Wizzard-Energy-P1
rm main.zip
```

After editing `/data/dbus-Home-Wizzard-Energy-P1/config.ini`, install the service. The installer starts it immediately:

```sh
chmod +x /data/dbus-Home-Wizzard-Energy-P1/install.sh
/data/dbus-Home-Wizzard-Energy-P1/install.sh
```

The installer registers the service under `/service` and arranges for it to be installed again after a Venus OS firmware update. Set the meter address and other options in `config.ini` before relying on the service.

## Configuration

| Setting | Purpose |
| --- | --- |
| `AccessType` | Keep `OnPremise` for the local meter API. |
| `Host` | IP address or hostname of the HomeWizard meter. |
| `DeviceInstance` | Venus OS D-Bus instance number; keep it unique. |
| `Role` | `grid` or `pvinverter` (lowercase). |
| `Position` | D-Bus position; normally `0` for the grid connection. |
| `Phases` | `1` or `3`, matching the electrical installation. |
| `CustomName` | Name shown for this meter in Venus OS. |
| `SignOfLifeLog` | Minutes between informational status log messages. |
| `LogLevel` | Python logging level such as `ERROR`, `WARNING`, or `INFO`. |

The service marks readings unavailable when the meter cannot be reached and retries in the background. If the meter is offline during startup, the D-Bus service still starts and fills in the meter serial number after the connection returns.

## Service commands

Run the scripts from the installed repository directory:

```sh
./restart.sh
./uninstall.sh
```

The service writes its log to `current.log` in the repository directory. Venus OS also supervises the process through `/service/dbus-Home-Wizzard-Energy-P1`.

## Development checks

The offline regression tests use fake DBus and GLib bindings; they do not connect to a meter, GX device, or ESS:

```sh
python3 -m unittest discover -s tests -v
```

## Background

This project was inspired by [RalfZim's Venus Fronius smart meter](https://github.com/RalfZim/venus.dbus-fronius-smartmeter), Victron's [dbus-smappee](https://github.com/victronenergy/dbus-smappee), and [dbus-serialbattery](https://github.com/Louisvdw/dbus-serialbattery).

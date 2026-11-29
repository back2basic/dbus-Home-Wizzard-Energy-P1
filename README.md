# dbus-HomeWizard-Energy-P1

An unofficial integration that publishes HomeWizard Energy P1 meter readings to Victron Venus OS over D-Bus. The GitHub repository and install directory retain their existing `Wizzard` spelling for compatibility.

## How it works

The service reads measurements from the HomeWizard local API and publishes them as a Victron grid meter or PV inverter service. HTTP polling runs in a background thread so a slow meter response does not block the Venus OS GLib/DBus event loop.

Configure the installation as one phase or three phase in `config.ini`. The meter's cumulative import/export values are already in kWh and are published in those units.

## Requirements

- A Victron GX device running Venus OS.
- A HomeWizard Energy P1 meter reachable from the GX device over the local network.
- A local network connection between the GX device and meter.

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
| `ApiVersion` | `1` for legacy HTTP or `2` for HTTPS with a bearer token. The current default is `1`. |
| `ApiTokenFile` | Path to the v2 token file, relative to this directory unless absolute. |
| `ApiTlsHostname` | Optional TLS hostname such as `appliance/p1dongle/<serial>` for certificate hostname validation. |
| `Host` | IP address or hostname of the HomeWizard meter. |
| `DeviceInstance` | Venus OS D-Bus instance number; keep it unique. |
| `Role` | `grid` or `pvinverter` (lowercase). |
| `Position` | D-Bus position; normally `0` for the grid connection. |
| `Phases` | `1` or `3`, matching the electrical installation. |
| `CustomName` | Name shown for this meter in Venus OS. |
| `SignOfLifeLog` | Minutes between informational status log messages. |
| `LogLevel` | Python logging level such as `ERROR`, `WARNING`, or `INFO`. |

The service marks readings unavailable when the meter cannot be reached and retries in the background. If the meter is offline during startup, the D-Bus service still starts and fills in the meter serial number after the connection returns.

## HomeWizard API v2

The P1 Meter supports API v2 on compatible firmware. V2 uses HTTPS, a bearer token, and `/api/measurement`; its measurement field names differ from v1 and some fields may be omitted. The service maps v2 values into the same D-Bus readings and calculates total import/export from tariff readings when the API omits a total.

V1 remains the default so existing installations continue to work. To switch an installation to v2:

1. In the HomeWizard app, check that the meter firmware supports API v2.
2. From a trusted local network, request a token as described in the [HomeWizard authorization guide](https://api-documentation.homewizard.com/docs/v2/authorization). The device initially returns `user:creation-not-enabled`; press the P1 Meter's button once, then repeat the request within 30 seconds.

   ```sh
   curl --insecure -X POST "https://<meter-host>/api/user" \
     -H "Content-Type: application/json" \
     -H "X-Api-Version: 2" \
     -d '{"name":"local/victron-venus"}'
   ```

   The first response is expected to be `user:creation-not-enabled`. After pressing the button, repeat the request and save the returned token in `api-token.txt` in the installation directory. Set its permissions to `600`; that filename is ignored by Git.
3. Set `ApiVersion = 2` in `config.ini` and restart the service. The service validates the HTTPS certificate against the included HomeWizard CA certificate. If you set `ApiTlsHostname`, it also validates the device hostname.

For stronger hostname validation, get the device serial from the authenticated `/api` endpoint and set `ApiTlsHostname` to `appliance/p1dongle/<serial>`, as described in HomeWizard's [TLS documentation](https://api-documentation.homewizard.com/docs/v2/authorization#ssl-certificate-validation-https).

The included CA certificate comes from HomeWizard's [official Python library](https://github.com/homewizard/python-homewizard-energy/blob/main/homewizard_energy/v2/cacert.py). The v2 token is not included in this repository. Do not commit the token file or copy the token into a tracked configuration file.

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

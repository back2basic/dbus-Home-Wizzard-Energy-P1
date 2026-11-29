#!/usr/bin/env python
# vim: ts=2 sw=2 et

import configparser
import logging
import os
import sys
import platform
import ssl
import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3 import PoolManager

if sys.version_info.major == 2:
    import gobject
else:
    from gi.repository import GLib as gobject
 
# our own packages from victron
sys.path.insert(1, os.path.join(os.path.dirname(__file__), '/opt/victronenergy/dbus-systemcalc-py/ext/velib_python'))
from vedbus import VeDbusService


class HomeWizardTLSAdapter(HTTPAdapter):
    """Verify HomeWizard's local CA, with optional device hostname validation."""

    def __init__(self, ca_file, tls_hostname=None):
        self._ssl_context = ssl.create_default_context(cafile=ca_file)
        self._tls_hostname = tls_hostname or False
        if not tls_hostname:
            # HomeWizard's local certificates use a device name, not the IP URL host.
            self._ssl_context.check_hostname = False
        super().__init__()

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs['ssl_context'] = self._ssl_context
        pool_kwargs['assert_hostname'] = self._tls_hostname
        if self._tls_hostname:
            pool_kwargs['server_hostname'] = self._tls_hostname
        self.poolmanager = PoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs
        )


class DbusHomeWizardEnergyP1Service:
    def __init__(self, paths, productname='HomeWizard Energy P1', connection='HomeWizard Energy P1 HTTP JSON service'):
        config = self._getConfig()
        self._config = config
        self._apiVersion = config.get('DEFAULT', 'ApiVersion', fallback='1').strip()
        if self._apiVersion not in ('1', '2'):
            raise ValueError("ApiVersion must be '1' or '2', got %r" % self._apiVersion)

        self._apiToken = None
        self._apiSession = None
        if self._apiVersion == '2':
            token_file = config.get('DEFAULT', 'ApiTokenFile', fallback='api-token.txt')
            if not os.path.isabs(token_file):
                token_file = os.path.join(os.path.dirname(os.path.realpath(__file__)), token_file)
            try:
                with open(token_file, 'r') as token_stream:
                    self._apiToken = token_stream.read().strip()
            except OSError as error:
                raise ValueError('Cannot read HomeWizard API token file %s: %s' % (token_file, error))
            if not self._apiToken:
                raise ValueError('HomeWizard API v2 requires a token in %s' % token_file)

            ca_file = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'homewizard-ca.pem')
            tls_hostname = config.get('DEFAULT', 'ApiTlsHostname', fallback='').strip() or None
            self._apiSession = requests.Session()
            self._apiSession.mount('https://', HomeWizardTLSAdapter(ca_file, tls_hostname))

        deviceinstance = int(config['DEFAULT']['DeviceInstance'])
        customname = config['DEFAULT']['CustomName']
        role = config['DEFAULT']['Role']

        allowed_roles = ['pvinverter','grid']
        if role in allowed_roles:
            servicename = 'com.victronenergy.' + role
        else:
            raise ValueError("Configured Role %r is not in the allowed list: %s" % (role, allowed_roles))

        phases = config['DEFAULT']['Phases']
        if phases not in ('1', '3'):
            raise ValueError("Configured Phases must be '1' or '3', got %r" % phases)

        if role == 'pvinverter':
            productid = 0xA144
        else:
            productid = 45069

        self._dbusservice = VeDbusService("{}.http_{:02d}".format(servicename, deviceinstance))
        self._paths = paths

        self._dbusservice.add_path('/Mgmt/ProcessName', __file__)
        self._dbusservice.add_path('/Mgmt/ProcessVersion', 'Unknown version; running Python ' + platform.python_version())
        self._dbusservice.add_path('/Mgmt/Connection', connection)
    
        # Create the mandatory objects
        self._dbusservice.add_path('/DeviceInstance', deviceinstance)
        self._dbusservice.add_path('/ProductId', productid)
        self._dbusservice.add_path('/DeviceType', 345) # ET340 energy meter device type.
        self._dbusservice.add_path('/ProductName', productname)
        self._dbusservice.add_path('/CustomName', customname)
        self._dbusservice.add_path('/Latency', None)
        self._dbusservice.add_path('/FirmwareVersion', 0.2)
        self._dbusservice.add_path('/HardwareVersion', 0)
        self._dbusservice.add_path('/Connected', 0)
        self._dbusservice.add_path('/Role', role)
        self._dbusservice.add_path('/Position', self._getP1Position()) # Normally only needed for pvinverter.
        self._serialPending = True
        self._dbusservice.add_path('/Serial', 'unknown')
        self._dbusservice.add_path('/UpdateIndex', 0)
        
        # add path values to dbus
        for path, settings in self._paths.items():
          self._dbusservice.add_path(
            path, settings['initial'], gettextcallback=settings['textformat'], writeable=True, onchangecallback=self._handlechangedvalue)
    
        # last update
        self._lastUpdate = 0
        self._lastError = None
        self._stopPolling = threading.Event()
        self._pollInterval = 0.5
        self._pollThread = None
        
        # add _signOfLife 'timer' to get feedback in log every 5minutes
        gobject.timeout_add(self._getSignOfLifeInterval()*60*1000, self._signOfLife)
    
    def _getConfig(self):
        config = configparser.ConfigParser()
        config.read("%s/config.ini" % (os.path.dirname(os.path.realpath(__file__))))
        return config;
 
 
    def _getSignOfLifeInterval(self):
        value = self._config['DEFAULT']['SignOfLifeLog']
        
        if not value: 
            value = 0
        
        return int(value)

    def _getP1Position(self):
        value = self._config['DEFAULT']['Position']
        
        if not value: 
            value = 0
        
        return int(value)


    def _getP1StatusUrl(self):
        accessType = self._config['DEFAULT']['AccessType']
        
        if accessType == 'OnPremise': 
            host = self._config['ONPREMISE']['Host']
            if self._apiVersion == '2':
                URL = 'https://%s/api/measurement' % host
            else:
                URL = 'http://%s/api/v1/data' % host
        else:
            raise ValueError("AccessType %s is not supported" % accessType)
        
        return URL

    @staticmethod
    def _v2EnergyTotal(meter_data, direction):
        total = meter_data.get('energy_%s_kwh' % direction)
        if total is not None:
            return total

        tariffs = [meter_data.get('energy_%s_t%d_kwh' % (direction, tariff)) for tariff in range(1, 5)]
        if not any(value is not None for value in tariffs):
            return None
        return sum(value for value in tariffs if value is not None)

    def _normalizeV2Data(self, meter_data):
        """Map v2 measurement names to the fields used by the existing D-Bus updater."""
        phases = self._config['DEFAULT']['Phases']
        unique_id = meter_data.get('unique_id')
        if unique_id:
            try:
                unique_id = bytes.fromhex(unique_id).decode('utf-8')
            except (TypeError, ValueError, UnicodeDecodeError):
                pass

        normalized = {
            'unique_id': unique_id,
            'active_power_w': meter_data.get('power_w'),
            'active_voltage_l1_v': meter_data.get('voltage_l1_v'),
            'active_voltage_l2_v': meter_data.get('voltage_l2_v'),
            'active_voltage_l3_v': meter_data.get('voltage_l3_v'),
            'active_current_l1_a': meter_data.get('current_l1_a'),
            'active_current_l2_a': meter_data.get('current_l2_a'),
            'active_current_l3_a': meter_data.get('current_l3_a'),
            'active_power_l1_w': meter_data.get('power_l1_w'),
            'active_power_l2_w': meter_data.get('power_l2_w'),
            'active_power_l3_w': meter_data.get('power_l3_w'),
            'total_power_import_kwh': self._v2EnergyTotal(meter_data, 'import'),
            'total_power_export_kwh': self._v2EnergyTotal(meter_data, 'export'),
        }
        if phases == '1':
            normalized['active_voltage_l1_v'] = (
                normalized['active_voltage_l1_v']
                if normalized['active_voltage_l1_v'] is not None
                else meter_data.get('voltage_v')
            )
            normalized['active_current_l1_a'] = (
                normalized['active_current_l1_a']
                if normalized['active_current_l1_a'] is not None
                else meter_data.get('current_a')
            )
            normalized['active_power_l1_w'] = (
                normalized['active_power_l1_w']
                if normalized['active_power_l1_w'] is not None
                else meter_data.get('power_w')
            )
        return normalized
  
  
    def _getP1Data(self):
        URL = self._getP1StatusUrl()
        if self._apiVersion == '2':
            meter_r = self._apiSession.get(
                URL,
                headers={
                    'Authorization': 'Bearer %s' % self._apiToken,
                    'X-Api-Version': '2',
                },
                verify=os.path.join(os.path.dirname(os.path.realpath(__file__)), 'homewizard-ca.pem'),
                timeout=5,
            )
        else:
            meter_r = requests.get(url=URL, timeout=5)
        
        # check for response
        meter_r.raise_for_status()
        
        meter_data = meter_r.json()
        
        # check for Json
        if not meter_data:
            raise ValueError("Converting response to JSON failed")

        if self._apiVersion == '2':
            meter_data = self._normalizeV2Data(meter_data)
        
        return meter_data
  
  
    def _signOfLife(self):
        logging.info("--- Start: sign of life ---")
        logging.info("Last _update() call: %s" % (self._lastUpdate))
        logging.info("Last '/Ac/Power': %s" % (self._dbusservice['/Ac/Power']))
        logging.info("--- End: sign of life ---")
        return True

    def start_polling(self):
        if self._pollThread is not None and self._pollThread.is_alive():
            return
        self._pollThread = threading.Thread(
            target=self._poll_meter,
            name='HomeWizardP1Poller',
            daemon=True,
        )
        self._pollThread.start()

    def _poll_meter(self):
        while not self._stopPolling.is_set():
            try:
                meter_data = self._getP1Data()
            except Exception as error:
                gobject.idle_add(self._setUnavailable, error)
            else:
                # DBus updates stay on the GLib main loop; only HTTP runs in this worker.
                gobject.idle_add(self._update, meter_data)
            self._stopPolling.wait(self._pollInterval)

    def _setUnavailable(self, error):
        was_connected = self._dbusservice['/Connected'] == 1
        data_paths = (
            '/Ac/Power', '/Ac/Current', '/Ac/Voltage',
            '/Ac/Energy/Forward', '/Ac/Energy/Reverse',
            '/Ac/L1/Voltage', '/Ac/L2/Voltage', '/Ac/L3/Voltage',
            '/Ac/L1/Current', '/Ac/L2/Current', '/Ac/L3/Current',
            '/Ac/L1/Power', '/Ac/L2/Power', '/Ac/L3/Power',
            '/Ac/L1/Energy/Forward', '/Ac/L1/Energy/Reverse',
            '/Ac/L2/Energy/Forward', '/Ac/L2/Energy/Reverse',
            '/Ac/L3/Energy/Forward', '/Ac/L3/Energy/Reverse',
        )
        for path in data_paths:
            if path in self._paths:
                self._dbusservice[path] = None
        self._dbusservice['/Connected'] = 0
        self._dbusservice['/UpdateIndex'] = (self._dbusservice['/UpdateIndex'] + 1) % 256
        if was_connected or self._lastError is None:
            logging.error('HomeWizard meter unavailable; readings marked unavailable: %s', error)
        self._lastError = str(error)
        return False
 
    def _update(self, meter_data):
        try:
            if self._serialPending and meter_data.get('unique_id'):
                self._dbusservice['/Serial'] = str(meter_data['unique_id'])
                self._serialPending = False

            # No remapping possible!
            # try:
            #     remapL1 = int(config['ONPREMISE']['L1Position'])
            # except KeyError:
            #     remapL1 = 1

            # if remapL1 > 1:
            #     old_l1 = meter_data['emeters'][0]
            #     meter_data['emeters'][0] = meter_data['emeters'][remapL1-1]
            #     meter_data['emeters'][remapL1-1] = old_l1
            phases = self._config['DEFAULT']['Phases']

            if phases == '1':
                # Send data to DBus for a single-phase system.
                self._dbusservice['/Ac/Power'] = meter_data['active_power_w']
                self._dbusservice['/Ac/L1/Voltage'] = meter_data['active_voltage_l1_v']
                # self._dbusservice['/Ac/L2/Voltage'] = meter_data['active_voltage_l2_v']
                # self._dbusservice['/Ac/L3/Voltage'] = meter_data['active_voltage_l3_v']
                self._dbusservice['/Ac/L1/Current'] = meter_data['active_current_l1_a']
                # self._dbusservice['/Ac/L2/Current'] = meter_data['active_current_l2_a']
                # self._dbusservice['/Ac/L3/Current'] = meter_data['active_current_l3_a']
                self._dbusservice['/Ac/L1/Power'] = meter_data['active_power_l1_w']
                # self._dbusservice['/Ac/L2/Power'] = meter_data['active_power_l1_w']
                # self._dbusservice['/Ac/L3/Power'] = meter_data['active_power_l1_w']
                self._dbusservice['/Ac/Energy/Forward'] = meter_data['total_power_import_kwh']
                self._dbusservice['/Ac/Energy/Reverse'] = meter_data['total_power_export_kwh']
                if '/Ac/L1/Energy/Forward' in self._paths:
                    self._dbusservice['/Ac/L1/Energy/Forward'] = meter_data['total_power_import_kwh']
                if '/Ac/L1/Energy/Reverse' in self._paths:
                    self._dbusservice['/Ac/L1/Energy/Reverse'] = meter_data['total_power_export_kwh']
            if phases == '3':
                # Send data to DBus for a three-phase system.
                self._dbusservice['/Ac/Power'] = meter_data['active_power_w']
                self._dbusservice['/Ac/L1/Voltage'] = meter_data['active_voltage_l1_v']
                self._dbusservice['/Ac/L2/Voltage'] = meter_data['active_voltage_l2_v']
                self._dbusservice['/Ac/L3/Voltage'] = meter_data['active_voltage_l3_v']
                self._dbusservice['/Ac/L1/Current'] = meter_data['active_current_l1_a']
                self._dbusservice['/Ac/L2/Current'] = meter_data['active_current_l2_a']
                self._dbusservice['/Ac/L3/Current'] = meter_data['active_current_l3_a']
                self._dbusservice['/Ac/L1/Power'] = meter_data['active_power_l1_w']
                self._dbusservice['/Ac/L2/Power'] = meter_data['active_power_l2_w']
                self._dbusservice['/Ac/L3/Power'] = meter_data['active_power_l3_w']
                self._dbusservice['/Ac/Energy/Forward'] = meter_data['total_power_import_kwh']
                self._dbusservice['/Ac/Energy/Reverse'] = meter_data['total_power_export_kwh']
                # self._dbusservice['/Ac/L1/Energy/Forward'] = (meter_data['emeters'][0]['total']/1000)
                # self._dbusservice['/Ac/L2/Energy/Forward'] = (meter_data['emeters'][1]['total']/1000)
                # self._dbusservice['/Ac/L3/Energy/Forward'] = (meter_data['emeters'][2]['total']/1000)
                # self._dbusservice['/Ac/L1/Energy/Reverse'] = (meter_data['emeters'][0]['total_returned']/1000) 
                # self._dbusservice['/Ac/L2/Energy/Reverse'] = (meter_data['emeters'][1]['total_returned']/1000) 
                # self._dbusservice['/Ac/L3/Energy/Reverse'] = (meter_data['emeters'][2]['total_returned']/1000) 

            # Old version
            #self._dbusservice['/Ac/Energy/Forward'] = self._dbusservice['/Ac/L1/Energy/Forward'] + self._dbusservice['/Ac/L2/Energy/Forward'] + self._dbusservice['/Ac/L3/Energy/Forward']
            #self._dbusservice['/Ac/Energy/Reverse'] = self._dbusservice['/Ac/L1/Energy/Reverse'] + self._dbusservice['/Ac/L2/Energy/Reverse'] + self._dbusservice['/Ac/L3/Energy/Reverse'] 
            
            # New Version - from xris99
            #Calc = 60min * 60 sec / 0.500 (refresh interval of 500ms) * 1000
            # if (self._dbusservice['/Ac/Power'] > 0):
            #     self._dbusservice['/Ac/Energy/Forward'] = self._dbusservice['/Ac/Energy/Forward'] + (self._dbusservice['/Ac/Power']/(60*60/0.5*1000))            
            # if (self._dbusservice['/Ac/Power'] < 0):
            #     self._dbusservice['/Ac/Energy/Reverse'] = self._dbusservice['/Ac/Energy/Reverse'] + (self._dbusservice['/Ac/Power']*-1/(60*60/0.5*1000))

            
            #logging
            logging.debug("House Consumption (/Ac/Power): %s" % (self._dbusservice['/Ac/Power']))
            logging.debug("House Forward (/Ac/Energy/Forward): %s" % (self._dbusservice['/Ac/Energy/Forward']))
            logging.debug("House Reverse (/Ac/Energy/Revers): %s" % (self._dbusservice['/Ac/Energy/Reverse']))
            logging.debug("---");
            
            # increment UpdateIndex - to show that new data is available an wrap
            self._dbusservice['/UpdateIndex'] = (self._dbusservice['/UpdateIndex'] + 1 ) % 256
            self._dbusservice['/Connected'] = 1
            self._lastError = None

            #update lastupdate vars
            self._lastUpdate = time.time()
        except Exception as e:
            self._setUnavailable(e)
        
        # return true, otherwise add_timeout will be removed from GObject - see docs http://library.isr.ist.utl.pt/docs/pygtk2reference/gobject-functions.html#function-gobject--timeout-add
        return False
    
    def _handlechangedvalue(self, path, value):
        logging.debug("someone else updated %s to %s" % (path, value))
        return True # accept the change

  
  
  
  
# Keep the original class name available for scripts that imported it directly.
DbusHomeWizzardEnergyP1Service = DbusHomeWizardEnergyP1Service


def getLogLevel():
    config = configparser.ConfigParser()
    config.read("%s/config.ini" % (os.path.dirname(os.path.realpath(__file__))))
    logLevelString = config['DEFAULT']['LogLevel']
    
    if logLevelString:
        level = logging.getLevelName(logLevelString)
    else:
        level = logging.INFO
        
    return level


def main():
    #configure logging
    logging.basicConfig(format='%(asctime)s,%(msecs)d %(name)s %(levelname)s %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
        level=getLogLevel(),
        handlers=[
            logging.FileHandler("%s/current.log" % (os.path.dirname(os.path.realpath(__file__)))),
            logging.StreamHandler()
        ])
 
    try:
        logging.info("Start");
    
        from dbus.mainloop.glib import DBusGMainLoop
        # Have a mainloop, so we can send/receive asynchronous calls to and from dbus
        DBusGMainLoop(set_as_default=True)
        
        #formatting 
        _kwh = lambda p, v: ('N/A' if v is None else str(round(v, 2)) + ' kWh')
        _a = lambda p, v: ('N/A' if v is None else str(round(v, 1)) + ' A')
        _w = lambda p, v: ('N/A' if v is None else str(round(v, 1)) + ' W')
        _v = lambda p, v: ('N/A' if v is None else str(round(v, 1)) + ' V')
        
        #start our main-service
        
        pvac_output = DbusHomeWizardEnergyP1Service(
            paths={
                '/Ac/Energy/Forward': {'initial': None, 'textformat': _kwh}, # energy bought from the grid
                '/Ac/Energy/Reverse': {'initial': None, 'textformat': _kwh}, # energy sold to the grid
                '/Ac/Power': {'initial': None, 'textformat': _w},
                
                '/Ac/Current': {'initial': None, 'textformat': _a},
                '/Ac/Voltage': {'initial': None, 'textformat': _v},
                
                '/Ac/L1/Voltage': {'initial': None, 'textformat': _v},
                '/Ac/L2/Voltage': {'initial': None, 'textformat': _v},
                '/Ac/L3/Voltage': {'initial': None, 'textformat': _v},
                '/Ac/L1/Current': {'initial': None, 'textformat': _a},
                '/Ac/L2/Current': {'initial': None, 'textformat': _a},
                '/Ac/L3/Current': {'initial': None, 'textformat': _a},
                '/Ac/L1/Power': {'initial': None, 'textformat': _w},
                '/Ac/L2/Power': {'initial': None, 'textformat': _w},
                '/Ac/L3/Power': {'initial': None, 'textformat': _w},
                '/Ac/L1/Energy/Forward': {'initial': None, 'textformat': _kwh},
                # '/Ac/L2/Energy/Forward': {'initial': 0, 'textformat': _kwh},
                # '/Ac/L3/Energy/Forward': {'initial': 0, 'textformat': _kwh},
                '/Ac/L1/Energy/Reverse': {'initial': None, 'textformat': _kwh},
                # '/Ac/L2/Energy/Reverse': {'initial': 0, 'textformat': _kwh},
                # '/Ac/L3/Energy/Reverse': {'initial': 0, 'textformat': _kwh},
                })
        pvac_output.start_polling()
        logging.info('Connected to dbus, and switching over to gobject.MainLoop() (= event based)')
        mainloop = gobject.MainLoop()
        mainloop.run()            
    except (ValueError, requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        logging.critical('Error in main type %s', str(e))
    except Exception as e:
        logging.critical('Error at %s', 'main', exc_info=e)
        
if __name__ == "__main__":
    main()

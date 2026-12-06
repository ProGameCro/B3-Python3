# -*- coding: utf-8 -*-

# ################################################################### #
#                                                                     #
#  FragGuard B3 bridge plugin                                         #
#                                                                     #
#  Connects BigBrotherBot (CoD4 parser) to the FragGuard Laravel      #
#  admin panel's "Server Control" feature:                            #
#    - polls /api/b3poll for pending admin actions (kick/ban/tempban/ #
#      warn/say/map/restart/rcon) and executes them through B3        #
#    - reports the outcome of each action back to /api/b3result       #
#    - pushes a live player snapshot to /api/b3players every few      #
#      seconds (powers the player list on the Server Control page)    #
#    - forwards B3's own kick/ban/tempban/warn actions (taken by any  #
#      other B3 plugin/admin, not just ones issued from the panel) to #
#      /api/pevents, same event feed FragGuard's own C plugin writes  #
#      to, so the panel shows one unified timeline                    #
#    - adds the in-game !fgstatus <player> admin command, which asks  #
#      FragGuard (not B3) whether a player is banned/flagged/VPN'd/   #
#      missing a CD-key, by IP                                        #
#                                                                     #
#  All HTTP calls are signed with the exact same HMAC-SHA256 scheme   #
#  already used by the FragGuard Windows client and the fragguard.c   #
#  server plugin:                                                    #
#      ts  = unix time (seconds)                                      #
#      sig = HMAC-SHA256(ts + "\n" + body, shared_secret), hex         #
#      headers: X-TS: <ts>, X-Sig: <sig>                              #
#  verified panel-side by ApiController::verify().                    #
#                                                                     #
# ################################################################### #

__author__ = 'FragGuard'
__version__ = '1.0'

import hashlib
import hmac
import json
import os
import re
import threading
import time

import b3
import b3.cron
import b3.events
import b3.plugin

from configparser import NoOptionError

try:
    import requests
except ImportError:
    requests = None


class FragguardPlugin(b3.plugin.Plugin):

    _adminPlugin = None

    # ---- settings (overridable from plugin_fragguard.ini) ----
    _base_url = 'https://ac.cod4x.org'
    _secret = ''
    _server_tag = ''
    _poll_interval = 3          # seconds between /api/b3poll checks
    _players_interval = 5       # seconds between /api/b3players pushes
    _http_timeout = 6
    _verify_ssl = True

    _cronPoll = None
    _cronPlayers = None

    # events we forward to /api/pevents when B3 itself performs them
    # (independent of anything the panel asked for)
    _forward_event_map = {}

    ####################################################################################################################
    #                                                                                                                  #
    #    STARTUP                                                                                                       #
    #                                                                                                                  #
    ####################################################################################################################

    def onLoadConfig(self):
        """
        Load plugin configuration from plugin_fragguard.ini
        """
        try:
            self._base_url = self.config.get('fragguard', 'base_url').rstrip('/')
        except NoOptionError:
            self.warning('no fragguard/base_url set, using default: %s' % self._base_url)

        try:
            self._secret = self.config.get('fragguard', 'secret')
        except NoOptionError:
            self.error('no fragguard/secret set in plugin_fragguard.ini - '
                       'this MUST match the "secret" in /opt/fragguard/config.json on the panel server, '
                       'the plugin will not be able to talk to the panel until this is set')

        try:
            self._server_tag = self.config.get('fragguard', 'server_tag')
        except NoOptionError:
            self._server_tag = self.console.game.gameName if hasattr(self.console, 'game') else 'cod4'
            self.warning('no fragguard/server_tag set, using: %s' % self._server_tag)

        try:
            self._poll_interval = self.config.getint('fragguard', 'poll_interval')
        except (NoOptionError, ValueError):
            pass

        try:
            self._players_interval = self.config.getint('fragguard', 'players_interval')
        except (NoOptionError, ValueError):
            pass

        try:
            self._verify_ssl = self.config.getboolean('fragguard', 'verify_ssl')
        except (NoOptionError, ValueError):
            pass

        if requests is None:
            self.error('python module "requests" is not installed - the fragguard plugin cannot function. '
                       'Install it with: pip3 install requests')

    def onStartup(self):
        """
        Initialize plugin.
        """
        self._adminPlugin = self.console.getPlugin('admin')
        if not self._adminPlugin:
            self.critical('could not find admin plugin, fragguard plugin disabled')
            return

        if not self._secret:
            self.error('fragguard plugin loaded but no secret configured - will not contact the panel')
            return

        # forward B3's own moderation actions (whoever/whatever triggered them) to the panel's unified event feed
        self.registerEvent('EVT_CLIENT_KICK', self.onClientKick)
        self.registerEvent('EVT_CLIENT_BAN', self.onClientBan)
        self.registerEvent('EVT_CLIENT_BAN_TEMP', self.onClientBan)
        self.registerEvent('EVT_CLIENT_WARN', self.onClientWarn)

        # register the in-game admin command
        self._adminPlugin.registerCommand(self, 'fgstatus', 20, self.cmd_fgstatus, 'fgs')

        # poll the panel for pending Server Control actions / push player snapshots.
        # B3's own cron (b3.cron.PluginCronTab) is minute-granularity, which is too coarse for a
        # few-seconds poll interval, so this runs off plain background daemon threads instead.
        self._startTimerLoop('poll', self._poll_interval, self.pollCommands)
        self._startTimerLoop('players', self._players_interval, self.pushPlayers)

        self.info('FragGuard bridge plugin started (panel: %s, server_tag: %s)' % (self._base_url, self._server_tag))

    def onEvent(self, event):
        """unused - we registerEvent() individually above"""
        pass

    ####################################################################################################################
    #                                                                                                                  #
    #    HELPERS                                                                                                       #
    #                                                                                                                  #
    ####################################################################################################################

    def _startTimerLoop(self, name, interval, func):
        """
        Run func() every `interval` seconds in a background daemon thread, for as long as the console is running.
        Used instead of B3's cron (which is minute-granularity) so polling can be a few seconds apart.
        """
        def _loop():
            # stagger the very first run a little so poll/players don't both fire at t=0
            time.sleep(2 if name == 'players' else 1)
            while self.console.working:
                try:
                    func()
                except Exception as e:
                    self.error('fragguard %s loop error: %s' % (name, e))
                time.sleep(max(1, interval))

        t = threading.Thread(target=_loop, name='fragguard-%s' % name)
        t.daemon = True
        t.start()

    def _sign(self, body):
        """
        Build the X-TS / X-Sig headers for a request body, using the shared HMAC-SHA256 scheme.
        """
        ts = str(int(time.time()))
        msg = (ts + "\n" + body).encode('utf-8')
        sig = hmac.new(self._secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()
        return {'X-TS': ts, 'X-Sig': sig, 'Content-Type': 'application/json'}

    def _post(self, path, payload):
        """
        POST a signed JSON request to the panel. Returns the parsed JSON response dict, or None on failure.
        """
        if requests is None or not self._secret:
            return None
        body = json.dumps(payload, separators=(',', ':'))
        headers = self._sign(body)
        url = self._base_url + path
        try:
            r = requests.post(url, data=body.encode('utf-8'), headers=headers,
                               timeout=self._http_timeout, verify=self._verify_ssl)
            if r.status_code != 200:
                self.warning('fragguard POST %s -> HTTP %s: %s' % (path, r.status_code, r.text[:200]))
                return None
            return r.json()
        except Exception as e:
            self.warning('fragguard POST %s failed: %s' % (path, e))
            return None

    def _get(self, path, params=None):
        """
        GET a signed request (ts/sig computed over an empty body, matching ApiController::verify()'s
        handling of GET requests with no body) from the panel.
        """
        if requests is None or not self._secret:
            return None
        headers = self._sign('')
        url = self._base_url + path
        try:
            r = requests.get(url, params=params or {}, headers=headers,
                              timeout=self._http_timeout, verify=self._verify_ssl)
            if r.status_code != 200:
                self.warning('fragguard GET %s -> HTTP %s: %s' % (path, r.status_code, r.text[:200]))
                return None
            return r.json()
        except Exception as e:
            self.warning('fragguard GET %s failed: %s' % (path, e))
            return None

    ####################################################################################################################
    #                                                                                                                  #
    #    EVENT FORWARDING -> /api/pevents                                                                             #
    #    (so the panel's unified Game Events log sees B3 actions too, whoever triggered them)                         #
    #                                                                                                                  #
    ####################################################################################################################

    def _reportEvent(self, ev_type, client, message=''):
        if not client:
            return
        self._post('/api/pevents', {
            'server': self._server_tag,
            'events': [{
                'type': ev_type,
                'name': client.name,
                'guid': client.guid or '',
                'ip': client.ip or '',
                'sev': 1,
                'message': message,
                'ts': int(time.time()),
            }],
        })

    def onClientKick(self, event):
        self._reportEvent('kick', event.client, 'B3 kick: %s' % (event.data or ''))

    def onClientBan(self, event):
        self._reportEvent('ban', event.client, 'B3 ban: %s' % (event.data or ''))

    def onClientWarn(self, event):
        self._reportEvent('warn', event.client, 'B3 warn: %s' % (event.data or ''))

    ####################################################################################################################
    #                                                                                                                  #
    #    PLAYER SNAPSHOT -> /api/b3players                                                                            #
    #                                                                                                                  #
    ####################################################################################################################

    def pushPlayers(self):
        players = []
        for c in self.console.clients.getList():
            try:
                ping = self.console.getPlayerPings().get(str(c.cid), 0)
            except Exception:
                ping = 0
            players.append({
                'cid': str(c.cid),
                'name': c.name,
                'guid': c.guid or '',
                'ip': c.ip or '',
                'team': getattr(c, 'team', ''),
                'score': getattr(c, 'score', 0),
                'ping': ping,
            })
        self._post('/api/b3players', {'server': self._server_tag, 'players': players})

    ####################################################################################################################
    #                                                                                                                  #
    #    COMMAND POLLING -> /api/b3poll, results -> /api/b3result                                                      #
    #                                                                                                                  #
    ####################################################################################################################

    def pollCommands(self):
        resp = self._get('/api/b3poll', {'server': self._server_tag})
        if not resp or 'commands' not in resp:
            return
        for cmd in resp['commands']:
            self._execCommand(cmd)

    def _execCommand(self, cmd):
        cid = cmd.get('id')
        ctype = cmd.get('type')
        payload = cmd.get('payload') or {}
        status = 'done'
        result = ''

        try:
            if ctype in ('kick', 'ban', 'tempban', 'warn'):
                target_cid = str(payload.get('cid', ''))
                reason = payload.get('reason', 'FragGuard panel action')
                client = self.console.clients.getByCID(target_cid)
                if not client:
                    status, result = 'error', 'client cid %s not found (disconnected?)' % target_cid
                elif ctype == 'kick':
                    client.kick(reason, keyword='fgpanel', admin=None)
                    result = 'kicked %s' % client.name
                elif ctype == 'ban':
                    client.ban(reason, keyword='fgpanel', admin=None)
                    result = 'banned %s' % client.name
                elif ctype == 'tempban':
                    duration = int(payload.get('duration', 60))  # minutes
                    client.tempban(reason, keyword='fgpanel', duration=duration, admin=None)
                    result = 'tempbanned %s for %s min' % (client.name, duration)
                elif ctype == 'warn':
                    client.warn(int(payload.get('duration', 1)), reason, keyword='fgpanel')
                    result = 'warned %s' % client.name

            elif ctype == 'say':
                msg = payload.get('msg', '')
                self.console.say(msg)
                result = 'said: %s' % msg

            elif ctype == 'map':
                mapname = payload.get('map', '')
                if not re.match(r'^[A-Za-z0-9_\-]+$', mapname or ''):
                    status, result = 'error', 'invalid map name'
                else:
                    self.console.changeMap(mapname)
                    result = 'changed map to %s' % mapname

            elif ctype == 'restart':
                self.console.write('map_restart')
                result = 'map restarted'

            elif ctype == 'rcon':
                raw = payload.get('cmd', '')
                out = self.console.write(raw)
                result = (out or '')[:500]

            else:
                status, result = 'error', 'unknown command type: %s' % ctype

        except Exception as e:
            status, result = 'error', str(e)

        self._post('/api/b3result', {'id': cid, 'status': status, 'result': result})

    ####################################################################################################################
    #                                                                                                                  #
    #    !fgstatus <player> - asks FragGuard (by IP) whether a connected player is banned/flagged/VPN/missing a key   #
    #                                                                                                                  #
    ####################################################################################################################

    def cmd_fgstatus(self, data, client=None, cmd=None):
        """
        <client> - show that player's FragGuard anticheat status (ban/VPN/flag/CD-key)
        """
        m = self._adminPlugin.parseUserCmd(data)
        if not m:
            client.message('^7Missing data, try !help fgstatus')
            return False

        sclient = self._adminPlugin.findClientPrompt(m[0], client)
        if not sclient:
            return

        resp = self._get('/api/pstatus', {'ip': sclient.ip})
        if not resp:
            client.message('^7FragGuard: could not reach the panel')
            return

        status = resp.get('status', 'unknown')
        extra = []
        if resp.get('winuser'):
            extra.append('win:%s' % resp['winuser'])
        if resp.get('hwid'):
            extra.append('hwid:%s' % resp['hwid'][:12])
        extra_s = (' (%s)' % ', '.join(extra)) if extra else ''

        color = {'ok': '^2', 'banned': '^1', 'vpn': '^3', 'flagged': '^3', 'nokey': '^3'}.get(status, '^7')
        client.message('^7FragGuard [%s]: %s%s%s' % (sclient.name, color, status, extra_s))

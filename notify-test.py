# -*- coding: utf-8 -*-
"""补货通知 · 分渠道测试服务

为什么需要它：RestockMonitor.exe 的 /api/test-notify 只会按 alert.channels
里的渠道全部发一遍，没法单独测某一个渠道。这个小服务补上这个能力。

监听 127.0.0.1:8898，只在本机用：
    GET  /api/health            健康检查
    GET  /api/test?ch=pushplus  只测手机推送
    GET  /api/test?ch=q3        只测微信群
    GET  /api/test?ch=both      两个都测
    GET  /ui.js                 给工作台页面注入的面板脚本

群 ID 和 token 每次都从 config.json 实时读 —— 用「换群.bat」换群后不用重启。
本服务只发「补货通知测试」，不发任何运维消息。
"""
import json
import os
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 自己就在监控目录里，直接按脚本所在目录定位，迁移到别的盘也不用改
BASE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(BASE, 'config.json')
LOG = os.path.join(BASE, 'logs', 'notify-test.log')
PORT = 8898

_OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg):
    line = '[%s] %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), msg)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def load_alert():
    with open(CFG, encoding='utf-8-sig') as f:
        return (json.load(f).get('alert') or {})


def send_pushplus(alert, title, text):
    token = (alert.get('pushplus_token') or '').strip()
    if not token:
        raise RuntimeError('config.json 里没有 pushplus_token')
    body = json.dumps({'token': token, 'title': title, 'content': text},
                      ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request('https://www.pushplus.plus/send', data=body,
                                 headers={'Content-Type': 'application/json'})
    with _OP.open(req, timeout=15) as r:
        j = json.loads(r.read().decode('utf-8', 'replace'))
    if str(j.get('code')) != '200':
        raise RuntimeError('PushPlus 返回 code=%s msg=%s' % (j.get('code'), j.get('msg')))
    return 'ok'


def send_q3(alert, title, text):
    q = alert.get('q3') or {}
    to_wxid = (q.get('to_wxid') or '').strip()
    if not to_wxid:
        raise RuntimeError('config.json 里没有 alert.q3.to_wxid')
    payload = json.dumps({
        'type': 105,
        'data': {'to_wxid': to_wxid, 'content': title + '\n' + text},
        'robot_wxid': (q.get('robot_wxid') or '').strip(),
    }, ensure_ascii=False).encode('utf-8')   # 必须 False，否则中文变 \uXXXX
    req = urllib.request.Request(q.get('url') or 'http://127.0.0.1:3008/api',
                                 data=payload,
                                 headers={'Content-Type': 'application/json'},
                                 method='POST')
    with _OP.open(req, timeout=15) as r:
        j = json.loads(r.read().decode('utf-8', 'replace'))
    if str(j.get('code')) != '200':
        raise RuntimeError('3Q 返回 code=%s msg=%s' % (j.get('code'), j.get('msg')))
    # 3Q 的 200 不可信，只能证明请求被受理
    return 'ok（3Q 说受理了，但要看群里是否真收到）'


UI_JS = r"""
(function () {
  if (window.__ntInstalled) return;
  window.__ntInstalled = true;
  var API = 'http://127.0.0.1:8898';

  function install() {
    var old = document.getElementById('nt-panel');
    if (old) old.parentNode.removeChild(old);   // 清掉旧版浮动面板

    var btn = document.getElementById('btn-test');
    if (!btn) return;

    if (!document.getElementById('nt-ch')) {
      var sel = document.createElement('select');
      sel.id = 'nt-ch';
      sel.title = '选择要测试的通知渠道';
      sel.style.cssText = 'width:auto;display:inline-block;vertical-align:middle;' +
        'margin-left:8px;padding:7px 10px;border-radius:7px;font-size:13px;' +
        'background:#0b0e12;border:1px solid #252c36;color:#e6edf3;cursor:pointer';
      sel.innerHTML =
        '<option value="both">两个渠道都测</option>' +
        '<option value="pushplus">只测手机</option>' +
        '<option value="q3">只测微信群</option>';
      btn.parentNode.insertBefore(sel, btn.nextSibling);
    }

    // 接管原按钮：按下拉框选的渠道发；测试服务没起时退回原来的全渠道测试
    btn.onclick = async function (ev) {
      var b = ev.currentTarget;
      var sel = document.getElementById('nt-ch');
      var ch = sel ? sel.value : 'both';
      var label = b.textContent;
      b.disabled = true;
      b.textContent = '发送中…';
      try {
        var r = await fetch(API + '/api/test?ch=' + ch, { cache: 'no-store' });
        var j = await r.json();
        if (j.ok) toast(j.summary || '已发送');
        else toast(j.summary || '发送失败', true);
      } catch (e) {
        try {
          await post('/api/test-notify');
          toast('测试服务没起，已按原方式发全部渠道');
        } catch (e2) {
          toast('发送失败: ' + e2.message, true);
        }
      } finally {
        b.disabled = false;
        b.textContent = label;
      }
    };
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', install);
  } else {
    install();
  }
})();
"""


class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        raw = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(raw)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), 'application/json; charset=utf-8')

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path

        if path == '/ui.js':
            return self._send(200, UI_JS, 'application/javascript; charset=utf-8')

        if path == '/api/health':
            return self._json({'ok': True, 'port': PORT})

        if path == '/api/test':
            qs = urllib.parse.parse_qs(u.query)
            ch = (qs.get('ch') or ['both'])[0]
            return self._test(ch)

        return self._json({'ok': False, 'error': 'not found'}, 404)

    def _test(self, ch):
        if ch not in ('pushplus', 'q3', 'both'):
            return self._json({'ok': False, 'error': 'ch 只能是 pushplus / q3 / both'}, 400)
        try:
            alert = load_alert()
        except Exception as e:
            return self._json({'ok': False, 'error': '读不到 config.json: %s' % e}, 500)

        title = '补货监控 · 渠道测试'
        text = ('如果你收到这条消息，说明这个渠道是通的。\n'
                '时间：%s\n渠道：%s' % (time.strftime('%Y-%m-%d %H:%M:%S'), ch))

        results, parts, ok_all = {}, [], True
        todo = ['pushplus', 'q3'] if ch == 'both' else [ch]
        for one in todo:
            try:
                if one == 'pushplus':
                    send_pushplus(alert, title, text)
                    results['pushplus'] = 'ok'
                    parts.append('手机推送 OK')
                else:
                    results['q3'] = send_q3(alert, title, text)
                    to = (alert.get('q3') or {}).get('to_wxid') or ''
                    parts.append('微信群 OK -> %s' % to)
            except Exception as e:
                ok_all = False
                results[one] = 'FAIL: %s' % e
                parts.append('%s 失败（%s）' % ('手机推送' if one == 'pushplus' else '微信群', e))

        summary = '；'.join(parts)
        log('test ch=%s -> %s' % (ch, summary))
        return self._json({'ok': ok_all, 'ch': ch, 'results': results, 'summary': summary})


def main():
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    except OSError as e:
        log('端口 %d 已被占用，说明已有实例在跑，本次退出（%s）' % (PORT, e))
        return
    log('=== 测试服务启动 127.0.0.1:%d ===' % PORT)
    try:
        srv.serve_forever()
    except Exception as e:
        log('服务异常退出: %s: %s' % (type(e).__name__, e))


if __name__ == '__main__':
    main()

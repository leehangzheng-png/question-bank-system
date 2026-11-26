"""Exercise the actual deployment command against a local HTTP server."""
import json
import socketserver
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
READY = {'code': 0, 'data': {'database': 'ok', 'status': 'ready'}}


@pytest.mark.parametrize('status,body,expected', [
    (200, READY, 0), (503, READY, 1),
    (200, {'code': 1, 'data': READY['data']}, 1),
    (200, {'code': False, 'data': READY['data']}, 1),
    (200, {'code': 0, 'data': {'database': 'ok', 'status': 'draining'}}, 1),
    (200, {'code': 0, 'data': {'database': 'error', 'status': 'ready'}}, 1),
    (200, {}, 1), (200, [], 1), (200, {'code': 0, 'data': None}, 1),
    (200, b'private-invalid-json', 1), (200, b'x' * 65537, 1),
    (302, READY, 1),
], ids=['ready', 'http-error', 'app-error', 'boolean-code', 'draining', 'database-error',
        'empty', 'list', 'null-data', 'invalid-json', 'oversized', 'redirect'])
def test_readiness_command(status, body, expected):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            if status == 302:
                self.send_header('Location', '/redirected')
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run([sys.executable, '-S', str(BACKEND / 'tools/check_readiness.py'),
                                     '--url', f'http://127.0.0.1:{server.server_port}/api/health'],
                                    capture_output=True, text=True, timeout=10)
            assert result.returncode == expected, result.stderr
            assert 'private-invalid-json' not in result.stdout + result.stderr
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_deployment_uses_shared_probe_and_fault_recovery():
    compose = yaml.safe_load((BACKEND.parent / 'docker-compose.yml').read_text(encoding='utf-8'))
    assert compose['services']['backend']['healthcheck']['test'] == ['CMD', 'python', 'tools/check_readiness.py']
    assert 'tools/check_readiness.py' in (BACKEND / 'Dockerfile').read_text(encoding='utf-8')
    ci = (BACKEND.parent / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert 'tools/check_readiness.py' in ci
    assert 'RENAME COLUMN path TO readiness_fault_path' in ci
    assert 'RENAME COLUMN readiness_fault_path TO path' in ci
    assert 'assert exc.code == 503' in ci


@pytest.mark.parametrize('wire', [
    b'private-status-line\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nprivate-chunk\r\n',
    b'HTTP/1.0 200 OK\r\n\r\n' + b'[' * 2000 + b']' * 2000,
], ids=['bad-status', 'bad-chunk', 'deep-json'])
def test_protocol_failures_have_fixed_diagnostics(wire):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(wire)

    with socketserver.TCPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run([sys.executable, '-S', str(BACKEND / 'tools/check_readiness.py'),
                                     '--url', f'http://127.0.0.1:{server.server_address[1]}/api/health'],
                                    capture_output=True, text=True, timeout=10)
            assert result.returncode == 1
            assert result.stderr == 'Backend is not ready\n'
            assert not result.stdout
        finally:
            server.shutdown()
            worker.join(timeout=5)

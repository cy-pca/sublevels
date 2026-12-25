"""A sublevels hub's site for the launcher's discovery tests (client/tests/app.sh): an HTTPS server
answering GET /.well-known/sublevels with DIR/body and the status in DIR/status (200 when absent),
read again for every request, so a test changes the answer between launches; DIR/location, when
present, is a Location header (a redirect). Every other path is a 404. It writes the port it
listens on to --port-file, and serves until killed.

    python3 -I fake_discovery.py --cert CERT --key KEY --dir DIR --port-file FILE
"""

import argparse
import http.server
import os
import ssl


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--port-file", required=True)
    args = ap.parse_args()

    def read(name: str, default: bytes = b"") -> bytes:
        try:
            with open(os.path.join(args.dir, name), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return default

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server's name)
            if self.path != "/.well-known/sublevels":
                self.send_error(404)
                return
            body = read("body")
            self.send_response(int(read("status", b"200").strip() or b"200"))
            location = read("location").strip()
            if location:
                self.send_header("Location", location.decode())
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a) -> None:  # quiet: the test reads the launcher's lines
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(args.cert, args.key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    with open(args.port_file, "w") as f:
        f.write(str(server.server_address[1]))
    server.serve_forever()


if __name__ == "__main__":
    main()

from http.server import BaseHTTPRequestHandler, HTTPServer

GREETING = "hello"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(GREETING.encode())

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    import sys

    HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def count_tokens(text):
    return max(1, len(text.split()))


class MockLLM:
    def __init__(self, reply="OK from mock", delay_s=0.0, faults=None, required_key=None, finish_reason="stop",
                 fault_cycle=None):
        self.reply = reply
        self.fault_cycle = list(fault_cycle or [])
        self.cycle_count = 0
        self.finish_reason = finish_reason
        self.delay_s = delay_s
        self.faults = list(faults or [])
        self.required_key = required_key
        self.requests = []
        self.lock = threading.Lock()
        self.server = None
        self.thread = None

    def pick_fault(self):
        with self.lock:
            if self.faults:
                return self.faults.pop(0)
            if self.fault_cycle:
                self.cycle_count += 1
                return self.fault_cycle[(self.cycle_count - 1) % len(self.fault_cycle)]
            return None

    def reply_text(self, request):
        return self.reply(request) if callable(self.reply) else self.reply

    def start(self, port=0):
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, status, payload, headers=None):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if self.path == "/v1/chat/completions":
                    kind = "openai"
                elif self.path == "/v1/messages":
                    kind = "anthropic"
                else:
                    return self.send_json(404, {"error": "not found"})
                key = self.headers.get("x-api-key") or self.headers.get("authorization", "").removeprefix("Bearer ")
                request = {"kind": kind, "path": self.path, "key": key, "body": body}
                with mock.lock:
                    mock.requests.append(request)
                if mock.required_key and key != mock.required_key:
                    return self.send_json(401, {"error": "bad key"})
                fault = mock.pick_fault()
                if fault and "sleep" in fault:
                    time.sleep(fault["sleep"])
                elif fault:
                    headers = {"retry-after": str(fault["retry_after"])} if "retry_after" in fault else {}
                    return self.send_json(fault["status"], {"error": fault.get("message", "injected fault")}, headers)
                if mock.delay_s:
                    time.sleep(mock.delay_s)
                text = mock.reply_text(request)
                prompt = json.dumps(body.get("messages", [])) + str(body.get("system", ""))
                tin, tout = count_tokens(prompt), count_tokens(text)
                if kind == "openai":
                    self.send_json(200, {"choices": [{"message": {"role": "assistant", "content": text},
                                                      "finish_reason": mock.finish_reason}],
                                         "usage": {"prompt_tokens": tin, "completion_tokens": tout}})
                else:
                    stop = "max_tokens" if mock.finish_reason == "length" else "end_turn"
                    self.send_json(200, {"content": [{"type": "text", "text": text}], "stop_reason": stop,
                                         "usage": {"input_tokens": tin, "output_tokens": tout}})

        class Server(ThreadingHTTPServer):
            request_queue_size = 256

            def handle_error(self, request, client_address):
                pass

        self.server = Server(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--delay", type=float, default=0.0)
    args = ap.parse_args()
    m = MockLLM(delay_s=args.delay).start(args.port)
    print(f"mock LLM on {m.url} (OpenAI: /v1/chat/completions, Anthropic: /v1/messages)")
    m.thread.join()

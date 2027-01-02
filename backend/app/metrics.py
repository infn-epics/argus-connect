"""For the cluster's Prometheus, on a port of their own that no ingress leads to (CONNECT_METRICS_PORT)."""
from prometheus_client import Counter, Gauge, Histogram, start_http_server

REQUESTS = Counter("connect_requests_total", "Requests answered", ["method", "route", "status"])
SECONDS = Histogram("connect_request_seconds", "Time to answer", ["method", "route"], buckets=(.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10))
MESSAGES = Counter("connect_messages_total", "Messages written", ["type"])
CONNECTED = Gauge("connect_websockets", "Clients connected to this replica")
FRAMES = Counter("connect_frames_total", "Frames sent to clients", ["type"])
CLOSED = Counter("connect_websockets_closed_total", "Connections ended by this side", ["code"])
FANOUT = Histogram("connect_fanout_seconds", "From an event's arrival to its frames being queued", buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 5))
ARGUS = Counter("connect_argus_answers_total", "Questions to ARGUS, by how they ended", ["state"])
ARGUS_SECONDS = Histogram("connect_argus_seconds", "Time to a whole answer", buckets=(1, 2, 5, 10, 20, 30, 60, 90, 120, 180))
BUS_UP = Gauge("connect_bus_up", "1 while this replica hears the events of the others")


def serve(port: int) -> None:
    if port:
        start_http_server(port)

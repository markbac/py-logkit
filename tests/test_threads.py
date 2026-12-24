"""Tests for carrying the log context into other threads."""

import threading

from ctxlogkit import ContextThreadPoolExecutor, bind_context, get_log_context, log_context


def test_bind_context_carries_the_context_into_a_thread():
    seen = {}

    def work():
        seen["request_id"] = get_log_context()["request_id"]

    with log_context(request_id="abc"):
        thread = threading.Thread(target=bind_context(work))
    thread.start()
    thread.join()

    assert seen == {"request_id": "abc"}


def test_bind_context_can_run_in_several_threads_at_once():
    barrier = threading.Barrier(3)
    seen = []

    def work():
        barrier.wait()
        seen.append(get_log_context()["request_id"])

    with log_context(request_id="shared"):
        bound = bind_context(work)
    threads = [threading.Thread(target=bound) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert seen == ["shared"] * 3


def test_executor_tasks_see_the_submitters_context():
    with ContextThreadPoolExecutor(max_workers=2) as pool:
        with log_context(request_id="r1"):
            first = pool.submit(lambda: get_log_context()["request_id"])
        with log_context(request_id="r2"):
            mapped = list(pool.map(lambda _: get_log_context()["request_id"], range(3)))

    assert first.result() == "r1"
    assert mapped == ["r2", "r2", "r2"]

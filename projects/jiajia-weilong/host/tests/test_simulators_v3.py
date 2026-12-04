from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest
from sim_pallet_algorithm import AlgorithmHandler
from sim_robot import RobotHandler, Server as RobotServer


def test_algorithm_simulator_uses_v3_ndjson_contract(tmp_path: Path) -> None:
    result = tmp_path / "result.json"
    result.write_text(
        json.dumps({"schema_version": "1.0", "pallets": []}), encoding="utf-8"
    )
    AlgorithmHandler.result_directory = tmp_path
    AlgorithmHandler.tasks = {}
    accepted = AlgorithmHandler.dispatch(
        {"protocol_version": 3, "type": "submit_plan", "request_id": "sample-r1"}
    )
    task_id = accepted["task"]["task_id"]
    response = AlgorithmHandler.dispatch(
        {"protocol_version": 3, "type": "get_result", "task_id": task_id}
    )
    assert response["type"] == "task_result"
    assert response["result"]["schema_version"] == "1.0"


@pytest.mark.parametrize('station', ['1', '2'])
def test_robot_simulator_accepts_24_fields_and_rejects_old_or_invalid_frames(station) -> None:
    RobotHandler.delay_seconds = 0.02
    RobotHandler.incoming_terminator = b";"
    RobotHandler.outgoing_terminator = b"\n"
    server = RobotServer(("127.0.0.1", 0), RobotHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with socket.create_connection(server.server_address, timeout=2.0) as connection:
            stream = connection.makefile("rb")
            assert stream.readline().decode().strip() == "READY"
            valid = ",".join([station, "300.5", "200", "150", "12.75"] + ["0"] * 19) + ";"
            connection.sendall(valid.encode("utf-8"))
            assert stream.readline().decode().strip() == f"PICKED,{station}"
            assert stream.readline().decode().strip() == f"PLACED,{station}"
            invalid = [[station] + ["0"] * n for n in (12, 18, 21, 22)]
            invalid += [[station, value, "200", "150", "0"] + ["0"] * 19
                        for value in ("0", "-1", "nan", "inf", "bad")]
            invalid += [[station, "300", "200", "150", value] + ["0"] * 19
                        for value in ("-1", "nan", "inf", "bad")]
            invalid += [[station, "300", "200", "150", "0", "nan"] + ["0"] * 18]
            invalid += [[station, "300", "200", "150", "0"] + ["0"] * 18 + [value]
                        for value in ("-1", "nan", "inf", "bad")]
            for fields in invalid:
                connection.sendall((",".join(fields) + ";").encode("utf-8"))
                assert stream.readline().decode().strip().startswith("PICK_FAILED,0")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

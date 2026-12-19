"""Run one RJDAP test scenario several times and collect the evidence.

Usage (from the repository root, inside WSL/Linux):
    python3 scripts/run_experiment.py baseline
    python3 scripts/run_experiment.py worker_crash
    sudo python3 scripts/run_experiment.py severe_loss     # needs root for tc
    sudo python3 scripts/run_experiment.py delayed_ack     # needs root for tc
    python3 scripts/run_experiment.py app_loss             # loss emulated inside the app, no root

Each run gets its own folder results/<scenario>/run_<N>/ with the server and
worker logs, packet logs (CSV), metrics (CSV), run_info.txt and, when tcpdump
is available and we are root, capture.pcap. One row per run is added to
results/<scenario>/summary.csv, and summary_stats.csv holds min/median/max.
"""

import argparse
import csv
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "rjdap")
NETEM = os.path.join(ROOT, "scripts", "netem")
PORT = 5000
WORKERS = 4

SCENARIOS = {
    # name: (netem profile or None, description)
    "baseline": (None, "no impairment"),
    "worker_crash": (None, "worker 1 killed with SIGKILL during execution"),
    "severe_loss": ("loss10", "tc netem loss 10% on the interface"),
    "delayed_ack": ("delay150", "tc netem delay 150ms on server outbound (UDP sport 5000)"),
    "app_loss": (None, "10% loss emulated inside server and workers (--drop-rate 0.1), no root needed"),
}


def run_command(command):
    return subprocess.run(command, capture_output=True, text=True)


def read_metrics(path):
    if not os.path.exists(path):
        return None
    with open(path, newline="") as metrics_file:
        return next(csv.DictReader(metrics_file))


def check_acceptance(scenario, server, workers, worker_codes, tasks):
    """Return (PASS/FAIL, reason) for one run, following the project criteria."""
    if server is None:
        return "FAIL", "server wrote no metrics"
    problems = []
    if int(server["tasks_completed"]) != tasks:
        problems.append(f"only {server['tasks_completed']}/{tasks} tasks completed")
    if int(server["wrong_results"]) != 0:
        problems.append("wrong results accepted")

    # Workers that were not killed must exit normally after SHUTDOWN
    for worker_id, code in worker_codes.items():
        if scenario == "worker_crash" and worker_id == 1:
            continue
        metrics = workers.get(worker_id)
        if code != 0 or metrics is None or metrics["exit_reason"] != "shutdown":
            problems.append(f"worker {worker_id} did not exit cleanly")

    if scenario == "baseline":
        computed = sum(int(m["tasks_computed"]) for m in workers.values())
        if computed != tasks:
            problems.append(f"{computed} executions for {tasks} tasks")
    if scenario == "worker_crash":
        if int(server["workers_timed_out"]) < 1 or int(server["reassigned_task_count"]) < 1:
            problems.append("crash not detected or nothing reassigned")
    if scenario in ("severe_loss", "app_loss"):
        if int(server["duplicate_results_dropped"]) < 1:
            problems.append("duplicate suppression never triggered")

    if problems:
        return "FAIL", "; ".join(problems)
    return "PASS", "all acceptance checks passed"


def run_once(scenario, run_number, seed, args, scenario_folder):
    run_folder = os.path.join(scenario_folder, f"run_{run_number}")
    shutil.rmtree(run_folder, ignore_errors=True)
    os.makedirs(run_folder)
    profile = SCENARIOS[scenario][0]
    info = []

    def note(text):
        line = f"{time.strftime('%H:%M:%S')} {text}"
        print(f"  {line}")
        info.append(line)

    note(f"scenario={scenario} run={run_number} seed={seed} tasks={args.tasks} "
         f"workers={WORKERS} compute_ms={args.compute_ms}")

    # Packet capture (needs root and tcpdump)
    capture = None
    if run_number <= args.pcap_runs:
        if shutil.which("tcpdump") and os.geteuid() == 0:
            pcap_path = os.path.join(run_folder, "capture.pcap")
            capture = subprocess.Popen(
                ["tcpdump", "-i", args.iface, "-w", pcap_path, "udp", "port", str(PORT)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1)
            note(f"tcpdump capturing on {args.iface} -> capture.pcap")
        else:
            note("pcap NOT captured: needs tcpdump installed and root")

    # Network impairment
    if profile:
        run_command(["bash", os.path.join(NETEM, "clear.sh"), args.iface])
        result = run_command(["bash", os.path.join(NETEM, "apply.sh"), args.iface, profile, str(PORT)])
        note(f"netem applied ({profile}) on {args.iface}:\n{result.stdout}{result.stderr}")

    drop = ["--drop-rate", "0.1"] if scenario == "app_loss" else []
    server_log = open(os.path.join(run_folder, "server.log"), "w")
    server = subprocess.Popen(
        [sys.executable, "-B", "-u", "server.py", "--tasks", str(args.tasks),
         "--min-workers", str(WORKERS), "--seed", str(seed),
         "--max-runtime", str(args.max_runtime), "--out", run_folder] + drop,
        cwd=SRC, stdout=server_log, stderr=subprocess.STDOUT)
    time.sleep(0.5)

    workers = {}
    worker_logs = []
    for worker_id in range(1, WORKERS + 1):
        log = open(os.path.join(run_folder, f"worker_{worker_id}.log"), "w")
        worker_logs.append(log)
        workers[worker_id] = subprocess.Popen(
            [sys.executable, "-B", "-u", "worker.py", str(worker_id),
             "--compute-ms", str(args.compute_ms), "--seed", str(seed),
             "--out", run_folder] + drop,
            cwd=SRC, stdout=log, stderr=subprocess.STDOUT)
    note(f"server and {WORKERS} workers started")

    try:
        if scenario == "worker_crash":
            time.sleep(args.crash_after)
            workers[1].kill()     # SIGKILL: a hard crash, no goodbye message
            note(f"worker 1 killed with SIGKILL {args.crash_after}s after start")

        try:
            server.wait(timeout=args.max_runtime + 30)
        except subprocess.TimeoutExpired:
            server.kill()
            note("server did not finish in time, killed")

        worker_codes = {}
        for worker_id, process in workers.items():
            try:
                worker_codes[worker_id] = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                worker_codes[worker_id] = "killed (hung)"
        note(f"server exit code {server.returncode}, worker exit codes {worker_codes}")
    finally:
        if profile:
            run_command(["bash", os.path.join(NETEM, "clear.sh"), args.iface])
            note("netem removed")
        if capture:
            time.sleep(0.5)
            capture.send_signal(signal.SIGINT)
            capture.wait(timeout=10)
        server_log.close()
        for log in worker_logs:
            log.close()

    server_metrics = read_metrics(os.path.join(run_folder, "server_metrics.csv"))
    worker_metrics = {}
    for worker_id in workers:
        metrics = read_metrics(os.path.join(run_folder, f"worker_{worker_id}_metrics.csv"))
        if metrics:
            worker_metrics[worker_id] = metrics

    status, reason = check_acceptance(scenario, server_metrics, worker_metrics,
                                      worker_codes, args.tasks)
    note(f"result: {status} ({reason})")
    with open(os.path.join(run_folder, "run_info.txt"), "w") as info_file:
        info_file.write("\n".join(info) + "\n")

    row = {"run": run_number, "seed": seed, "status": status, "reason": reason}
    if server_metrics:
        row.update(server_metrics)
    idle_times = [float(m["worker_idle_time_ms"]) for m in worker_metrics.values()]
    row["worker_idle_time_ms_mean"] = round(statistics.mean(idle_times), 1) if idle_times else ""
    row["tasks_executed_by_workers"] = sum(int(m["tasks_computed"]) for m in worker_metrics.values())
    row["result_retransmissions"] = sum(int(m["result_retransmissions"]) for m in worker_metrics.values())
    row["results_given_up"] = sum(int(m["results_given_up"]) for m in worker_metrics.values())
    row["duplicate_dispatches"] = sum(int(m["duplicate_dispatches"]) for m in worker_metrics.values())
    row["stale_acks_ignored"] = sum(int(m["stale_acks_ignored"]) for m in worker_metrics.values())
    row["pcap"] = "capture.pcap" if capture else ""
    return row


def write_summary(scenario_folder, rows):
    with open(os.path.join(scenario_folder, "summary.csv"), "w", newline="") as summary_file:
        writer = csv.DictWriter(summary_file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    # min / median / max of each numeric metric over all runs
    numeric = ["total_completion_time_ms", "reassigned_task_count",
               "duplicate_results_dropped", "worker_idle_time_ms_mean",
               "dispatch_retransmissions", "result_retransmissions",
               "tasks_executed_by_workers"]
    with open(os.path.join(scenario_folder, "summary_stats.csv"), "w", newline="") as stats_file:
        writer = csv.writer(stats_file)
        writer.writerow(["metric", "min", "median", "max", "runs"])
        for name in numeric:
            values = [float(r[name]) for r in rows if r.get(name) not in (None, "")]
            if values:
                writer.writerow([name, min(values), statistics.median(values), max(values), len(values)])


def main():
    parser = argparse.ArgumentParser(description="Run an RJDAP test scenario")
    parser.add_argument("scenario", choices=list(SCENARIOS))
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--seed", type=int, default=1, help="seed of the first run")
    parser.add_argument("--tasks", type=int, default=1000)
    parser.add_argument("--compute-ms", type=float, default=5)
    parser.add_argument("--crash-after", type=float, default=0.8,
                        help="seconds after start to kill worker 1")
    parser.add_argument("--iface", default="lo", help="network interface for tc/tcpdump")
    parser.add_argument("--pcap-runs", type=int, default=2, help="capture pcap for the first N runs")
    parser.add_argument("--max-runtime", type=float, default=300)
    args = parser.parse_args()

    profile = SCENARIOS[args.scenario][0]
    if profile and os.geteuid() != 0:
        sys.exit("This scenario uses tc netem and must run as root (sudo).")

    scenario_folder = os.path.join(ROOT, "results", args.scenario)
    os.makedirs(scenario_folder, exist_ok=True)
    print(f"Scenario {args.scenario}: {SCENARIOS[args.scenario][1]}")
    print(f"Python {platform.python_version()}, {platform.system()} {platform.release()}")

    rows = []
    for run_number in range(1, args.runs + 1):
        rows.append(run_once(args.scenario, run_number, args.seed + run_number - 1,
                             args, scenario_folder))

    write_summary(scenario_folder, rows)
    passed = sum(1 for r in rows if r["status"] == "PASS")
    print(f"{passed}/{len(rows)} runs passed. Summary: results/{args.scenario}/summary.csv")


if __name__ == "__main__":
    main()

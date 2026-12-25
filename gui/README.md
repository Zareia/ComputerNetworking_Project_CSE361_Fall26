# Team 19 · Live UDP lab

Run the Team 19 command server and four workers on one computer, or split the workers across your own computers on a trusted private IPv4 network. The four project modules in `src/rjdap/` are checked against revision `ba1464b8736cca8ec4498bd1aa4c20edcacb2573`. The controller, relay and dashboard are separate additions.

## Start the app

1. Clone or extract the full repository to a writable folder on each computer. Use macOS or Linux with Python 3.10+ and a modern browser. There are no packages to install. Native Windows support is untested and the supervisor uses POSIX APIs.
2. On macOS, double-click **Start Live.command**. Alternatively, open a terminal in the repository’s `gui/` folder and run the command below. Use your ordinary account.
3. The default browser opens a private local URL. If needed, paste the exact address printed in the terminal into your own browser. Keep that terminal open. Opening dashboard.html as a file will not connect to the controller.
4. Select **Quit lab** or press Ctrl-C in the terminal when finished. Closing a browser tab alone leaves the controller running for up to ten minutes without API activity. Stop or quit on every computer.

```sh
python3 -I -B -S live.py
```

Use `python3 -I -B -S live.py --loopback-only` to restrict the controller to 127.0.0.1. Add `--no-browser` to print the private address without opening it automatically. A fresh controller gets a new local port and token. Protect that URL like a password.

## One computer

Choose **This computer**, select a scenario and press **Run scenario**. For a staged demo, press **Start server**, then **Start workers**. The four workers launch together. Try 20 ms per task for a slower presentation. The original setting is 5 ms. A baseline also has **Crash worker 1** while running. For a reliable demonstration of a kill during dispatch, select **Worker crash** before starting.

Each local run uses one real Python server process, four worker processes and real IPv4 UDP sockets. Each endpoint communicates through a UDP relay. It records events and can introduce the selected faults. The private dashboard uses HTTP over loopback. The topology animation shows active connections. Its dots are illustrative. The event table shows the latest 40 recorded events, newest first. **Freeze view** pauses only that table.

## Two or more computers

Use only consenting participants' devices on a trusted LAN where UDP is already permitted. Use a fresh pairing code for each run. Do not expose the dashboard, forward ports or share the private browser URL. Each machine has its own local browser. There is no remote shell or discovery service.

| Computer | Mode | Example local IPv4 | Worker selection |
|---|---|---|---|
| A | LAN host | 192.168.1.10 | Server |
| B | LAN worker | 192.168.1.20 | 1, 2, 3, 4 for two computers or 1, 3 for three |
| C, if used | LAN worker | 192.168.1.30 | 2, 4 for three computers |

1. Start the app on each device. Substitute the actual private IPv4 address assigned to each device. Use the same UDP port everywhere, default 47319. Pre-fill the fields before starting the server.
2. On A, choose **LAN host**, set its own address, scenario, seed and work time, then press **Start LAN server**. Share the displayed pairing code privately with just the worker operators.
3. On B and any other worker machines, choose **LAN worker**. Enter the local device address in **My private IPv4** and A's address in **Host IPv4**. Paste the code, tick the IDs to run here and press **Join session**. Select each ID once across all devices.
4. When A shows W1 through W4 paired, press **Start workers** on A within 75 seconds of starting the server. Each paired app launches its own selected workers. The host controls the scenario. The crash scenario kills the child for W1 on its own computer.
5. Check the host's final verdict and each worker machine's exit status. Select **Download run ZIP** separately on each device. Pair again with a new code for the next run. If joining stalls, check IPs, port, ID overlap, code and whether the LAN allows device-to-device UDP. Stop all controllers' current runs before retrying.

The host binds the chosen LAN IPv4 and port. Worker bridges bind their own private IPv4 on an ephemeral UDP port. The project processes keep local UDP sockets. Between devices the relays carry each original RJDAP datagram in a 31-byte authenticated envelope with sequence tracking and a truncated HMAC-SHA256 tag. Pairing messages use this same bridge. This is real UDP traffic with extra framing and timing overhead. The bridge does not encrypt contents. In a LAN trace the outer packets differ from raw RJDAP, and the project CSVs show local relay addresses. Use this lab for demonstration and measurement with that distinction disclosed.

## Reading the results

| Scenario | What happens |
|---|---|
| Baseline | No deliberate impairment. Check 1,000 distinct IDs, zero duplicate receipts and all workers participating. Check computation counts on each worker device separately. |
| Worker crash | The controller kills W1 on a dispatch after 250 local-mode completions or 64 replies from W1 in paired mode. The host checks actual owner changes, one timeout and complete results. |
| 10% loss | The host relay randomly drops approximately one in ten application datagrams in both directions. Compare relay drops with repeated result receipts. Timing affects the result even with a fixed seed. |
| 150 ms delay | The relay holds server outbound application messages, including dispatches and ACKs. The summary reports ACK hold time. |
| Fragment reordering | Task 10's tail is sent twice ahead of its first fragment. The first ACK for task 1 is withheld. This is an extra recovery probe. |
| External impairment | LAN mode only. No faults added. A separate, pre-existing test environment must supply and document any impairment. Selecting this option alone does not demonstrate it. |

All runs use 1,000 tasks. The host reconstructs sums from dispatch fragments and checks observed replies. At completion it reconciles first results and metrics against the server CSV. The worker dashboard shows the subset observed on that device. Worker receipt counts can differ from host counts when packets are lost or retried. The relay can abort on invalid traffic. These checks neither change nor repair the project's own acceptance logic.

**Sequentially** on assignment p. 5 needs clarification. Peak outstanding above one indicates overlapping dispatches. ID mismatches show out-of-order first receipts. Neither tells you how many CPU instructions ran simultaneously. The **Finished** status checks completion and scenario-specific conditions, without imposing a serial scheduling rule.

Each run creates a unique `gui/runs/<time>-<mode>-<random>/` directory, including partial results if stopped. It contains process logs, project CSVs, relay.csv and summary.json. Completed host/local runs add order.csv. **Download run ZIP** packages that machine's files. History is scoped to the current controller. Existing folders survive relaunching. Check absolute local paths, process IDs and private addresses before sharing results. A killed worker may lack its final metrics. The launcher line-buffers packet CSV output to retain pre-crash rows.

The lab limits a controller to one session at a time and 30 starts per launch. Each session has a 75-second pairing window, 50 seconds of execution and traffic/event limits. Subprocesses have resource limits and a 135-second lifetime cap. Application safeguards do not provide OS-level network isolation. Use an intact copy of the repository.

**Replay & compare** and **Report graphs** display the original 25 stored runs and six historical figures. The live session table and exported run files are separate. No capture, Linux netem setup, system configuration, upload or package installation is performed. A loopback test does not validate a physical LAN or satisfy independently required netem, PCAP and repetition evidence.

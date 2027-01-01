"""Regenerate the technical report with python report.py."""

import json
from pathlib import Path
import reportlab
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

for name in ["Vera", "VeraBd"]:
    pdfmetrics.registerFont(
        TTFont(name, str(Path(reportlab.__file__).parent / "fonts" / (name + ".ttf")))
    )
from reportlab.lib.colors import HexColor
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import simpleSplit

rows = json.load(open("study.json"))
c = Canvas("CHRONOS-report.pdf", pagesize=(612, 792))
c.setTitle("CHRONOS | Scheduling under shared delays")
navy = "#112943"
green = "#067b6c"
muted = "#496278"
white = "#ffffff"


def rect(x, y, w, h, color):
    c.setFillColor(HexColor(color))
    c.rect(x, 792 - y - h, w, h, fill=1, stroke=0)


def txt(x, y, s, size=10, color=navy, font="Vera"):
    c.setFillColor(HexColor(color))
    c.setFont(font, size)
    c.drawString(x, 792 - y, s)


def start(i, name, title):
    global y
    rect(0, 0, 612, 9, green)
    txt(44, 44, "CHRONOS   /   NSH 2027", 11, green, "VeraBd")
    txt(417, 44, name, 10, muted, "VeraBd")
    txt(44, 94, title, 21, navy, "VeraBd")
    rect(44, 744, 524, 1, "#dce5eb")
    txt(44, 764, "PROJECT CHRONOS     /     TECHNICAL REPORT", 9, muted, "Vera")
    txt(521, 764, f"0{i} / 04", 9, muted, "Vera")
    y = 124


def heading(s):
    global y
    y += 9
    txt(44, y, s, 13, green, "VeraBd")
    y += 21


def para(s):
    global y
    for line in simpleSplit(s, "Vera", 10, 519):
        txt(44, y, line, 10, navy)
        y += 14
    y += 8


def page():
    assert y <= 750, y
    c.showPage()


start(1, "01  /  DESIGN", "Planning for a station that runs late")
para(
    "The four-day starter requests 119.93 crew-hours under a 100-hour cap. A useful planner must decide which projects to protect, then leave enough slack for the people, equipment and handoffs that those projects share."
)
rect(44, y, 524, 82, navy)
for j, (a, b) in enumerate(
    [
        ("33 / 60", "tasks reserved"),
        ("91.0%", "simulated success"),
        ("7 / 7", "mandatory projects"),
    ]
):
    txt(62 + j * 175, y + 36, a, 21, white, "VeraBd")
    txt(62 + j * 175, y + 58, b, 10, "#91e0ca")
y += 104
para(
    "Public T1, example weights, seed 42027. These figures use a local replay with 2,000 held-out draws. The independent organizer simulator and hidden correlations are unavailable."
)
heading("Decision variables and objective")
para(
    "Choose a project subset, execution mode, team and integer start per activity. Durations use the ceiling of the mode mean. For each precedence arc, the chosen start or finish difference must lie between the mean minimum lag and its optional upper bound. Completing a project earns its weight. An incomplete project loses its full omission penalty."
)
para(
    "Rank plans by weighted success probability, expected net points divided by base project value, and crew balance, less the normalized tail loss and proximity-weighted churn. Weights and churn multipliers come from the active profile. Near-term shifts, drops and changes of team or mode are expensive. A project introduced in flight has zero omission cost."
)
heading("Paired simulation and neighborhood repair")
para(
    "The scheduler first builds multiple feasible calendars under different reserve quantiles and project orders. It replays each against the same keyed delay samples. If a task frequently fails, search removes that task and its successors. It can also move a nearby task from a different project and that task’s successors. This frees the contested slot for a new team or mode."
)
para(
    "An optional project can challenge the incumbent on its own. A second sample bank compares the five highest-ranked candidates before the selected schedule receives a fresh estimate. This reduces the advantage of a candidate that escaped rare overruns in the first sample. A time guard can skip later passes."
)
page()
start(2, "02  /  ENGINE", "Calendars, distributions and replay")
heading("Feasible placements")
para(
    "One bit per minute represents free time. Intersect crew shifts, protected intervals, hardware reservations and external windows. To test a duration d, intersect progressively shifted copies of the mask, doubling the verified run length until d minutes fit. Static compatibility includes tagged exercise blocks. Dynamic reservations include directional flush, transit and setup gaps."
)
para(
    "Teams enumerate distinct crew covering required roles. Consumables use running inventory after resupply. Shared resources use time-indexed residual capacity, with pointwise minimum across overlapping outages, eclipse limits and deratings. Search rolls back incomplete project insertions. It uses bounded backtracking, so a failed search is not an infeasibility proof."
)
heading("Sampling under shared delays")
para(
    "For each activity or stochastic lag, transform rho times a shared Gaussian factor plus independent noise scaled by sqrt(1 - rho squared) through the normal CDF. Apply the requested inverse CDF to this percentile. Factor names use lexical order. When covariance is withheld the factors are independent, but activities sharing a factor remain correlated."
)
para(
    "mPERT uses a beta quantile. Triangular, shifted lognormal, Weibull and gamma use direct inverse transforms. Truncated normal renormalizes its density. Empirical data use a weighted step CDF or Gaussian kernel smoothing. Mixtures and smoothed empirical distributions use numerical inversion so a common percentile survives multimodality. Physical bounds clamp draws."
)
heading("Operational policy")
para(
    "Dispatch floors equal nominal starts. The local vectorized evaluator propagates realized lags and completions, preserving planned crew and unary orders. It checks planned spans before launch and charges overruns against hard constraints. Total loss sums mandatory deadline excess, perishable overshoot and window excess. Tail loss averages draws at or above the sample 95th percentile, including ties."
)
para(
    "The replay approximates the grader. It keeps a fixed crew order when jobs slip, checks aggregate power overload after dispatch, and models random mode failure as one immediate repeat when a rework distribution is absent. The live failure endpoint instead accepts an explicit rework task. These choices can affect calibration."
)
heading("Cost")
para(
    "For H minutes, free-run discovery costs O(H log d) bit operations per calendar. Role enumeration grows as C to the number of roles. Worst-case replay includes O(K N squared) pair checks, plus O(K H) per cumulative resource. Capacity sweeps process at most 128 scenarios at once."
)
page()
start(3, "03  /  EVIDENCE", "Which choices helped?")
para(
    "Each row evaluates the seed 42027 plan with 2,000 correlated trials at seed 99101. Solve time is the mean of two runs with seeds 42027 and 42028. Wilson intervals cover simulation sampling error only. The rows share one test mission and cannot establish performance across missions."
)
cols = [50, 155, 195, 246, 355, 418, 474, 530]
for mixed, title in [
    (False, "Public starter  /  mPERT"),
    (True, "Mixed durations  /  seven replacement families"),
]:
    heading(title)
    rect(44, y - 13, 524, 21, navy)
    for x, s in zip(
        cols,
        ["Planner", "Jobs", "r (%)", "95% CI (%)", "CVaR", "Net U", "Points", "Sec"],
    ):
        txt(x, y, s, 9, white, "VeraBd")
    y += 21
    for r in rows:
        if r["mix"] != mixed:
            continue
        if r["variant"] == "full":
            rect(44, y - 13, 524, 20, "#d9f3e9")
        label = {
            "mean": "Mean only",
            "independent": "Independent",
            "full": "Full",
            "fatigue": "Full + fatigue",
            "mpert": "mPERT only",
        }[r["variant"]]
        vals = [
            label,
            str(r["tasks"]),
            f"{r['robustness'] * 100:.2f}",
            " - ".join(f"{v * 100:.2f}" for v in r["ci_95"]),
            f"{r['cvar_95_loss']:.1f}",
            f"{r['net_utility']:.3f}",
            f"{r['expected_utility']:.0f}",
            f"{r['mean_time']:.2f}",
        ]
        for x, s in zip(cols, vals):
            txt(x, y, s, 9, navy, "VeraBd" if label == "Full" else "Vera")
        y += 20
    y += 5
para(
    "CVaR is in minutes. Net U clips expected net points divided by the base value to [-1, 1.5]. For the mixed test, replace all modes of the first activity in each project, cycling through the seven non-mPERT examples in file order. The mPERT-only row plans from original inputs and replays against these swaps. Such plans can violate the new support bounds."
)
heading("Reading the comparison")
para(
    "Mean-only ranks by nominal reward. Independent omits shared shocks during search. Full search raises starter success from 53.7% to 91.0% versus independent, but its tail loss is higher. Mixed-family success improves over the mPERT-only planner at a substantial tail cost. The medical spin handoff appears in about 59% of failed mixed trials."
)
para(
    "Fatigue mode adds load during work and exponential recovery while idle. Duration scales by one plus gamma times maximum squared starting fatigue (default gamma 0.2). Its starter plan buys four more jobs with a 0.7 percentage-point decrease in estimated success. Peak simulated fatigue was 0.454. This comparison includes a change in assignment preferences."
)
page()
start(4, "04  /  OPERATIONS", "Repair, evidence and limitations")
heading("Replanning protocol")
para(
    "Event injection records mission time and freezes completed and active work. A matched overrun updates the actual end once. A nonmatching reference uses the supplied increment for an active task. A completed task stays untouched. Crew loss, outages, power limits and shifted windows change future calendars. A new science project competes until its expiry."
)
para(
    "On preemption, an announced interruption uses the latest available checkpoint. An immediate interruption saves checkpointed work, charges lost time and adds resume overhead. The resumed segment can use another qualified team. Explicit task failure inserts a mandatory rework step before finish-based successors. Changes and known faults appear in the in-memory audit trail."
)
para(
    "During repair, the original project selection competes with new science and full repacking. This matters when a crew member drops out and an apparent gap tempts the scheduler to add too much work. The interface marks changed reservations and exposes a before-and-after table with team, time, estimated success and normalized churn."
)
heading("What a crew member can inspect")
para(
    "Select a reservation to see release, crew, hardware and precedence constraints. The smallest local margin determines the displayed duration-only exceedance risk. The risk list instead reports the fraction of failed scenarios involving each activity. These shares can overlap. A project omission estimate is a direct point difference, not a simulated causal effect."
)
heading("Reproduction and compute")
para(
    "Run python -m unittest -v and python benchmark.py from the project root. The public validator checks the baseline and five repairs. The test adds the event project to the validator catalog and separately checks outage spans. The comparative study used a four-vCPU Linux environment and reached about 102 MiB peak process RSS. No training or network inference is required."
)
para(
    "The demo uses a synthetic 6-crew, 7-day, 120-task case. A separate synthetic 500-task stress run evaluated a 392-task candidate in about 5.4 seconds at K = 2,000. That candidate succeeded in only 0.2% of trials. Densely packed missions remain a weakness. No hidden-tier score or flight safety guarantee is implied."
)
heading("Sources")
para(
    "NSH 2027 PS-01, sections 3-9, and its starter data and validator. Saint-Guillain et al., Enabling Astronaut Self-Scheduling using a Robust Advanced Modelling and Scheduling system, arXiv:2301.08248 (2023)."
)
page()
c.save()

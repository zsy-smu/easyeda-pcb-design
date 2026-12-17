"""Try ordered search variants only after failure, under explicit aggregate caps."""
import sys

import plan_board_routes as board_router
from check_copper_connectivity import number
from plan_negotiated_routes import bound, require


def variants(board, initial, config):
    require(isinstance(config, dict) and set(config) == {"variants", "maxExpandedTotal", "maxAttempts"},
            "Declare recovery variants and both aggregate limits")
    items = config["variants"]
    require(isinstance(items, list) and 1 <= len(items) <= 7, "Specify 1 to 7 recovery variants")
    bound(initial["maxExpandedTotal"], 1, 2_000_000)
    bound(initial["maxAttempts"], 1, 1024)
    bound(config["maxExpandedTotal"], initial["maxExpandedTotal"], 2_000_000)
    bound(config["maxAttempts"], initial["maxAttempts"], 1024)
    seen = set()
    for option in [{}] + items:
        require(isinstance(option, dict) and option.keys() <= {
                    "twoLayerStrategy", "gridPhase", "retryUnresolvedFirst", "searchGridMm"},
                "Only scheduling, search direction or sampling grid may change")
        candidate = dict(initial, **option)
        prefer = candidate.pop("retryUnresolvedFirst", False)
        spacing = number(candidate.pop("searchGridMm", initial["rules"]["grid"]), True)
        require(type(prefer) is bool, "retryUnresolvedFirst must be a boolean")
        board_router.validate_search(board["copperLayers"], candidate)
        key = (candidate.get("twoLayerStrategy"), tuple(candidate.get("gridPhase", [0, 0])),
               prefer, spacing)
        require(key not in seen, "Duplicate search variant")
        seen.add(key)
    return [{}] + items


def solve(board, request):
    require("recovery" in request, "Explicit recovery budget required")
    config = request["recovery"]
    initial = {k: v for k, v in request.items() if k != "recovery"}
    require(not {"retryUnresolvedFirst", "searchGridMm"}.intersection(initial),
            "Specify scheduling and trial grid overrides only in recovery variants")
    runs = variants(board, initial, config)
    expanded = attempts = 0
    trials = []
    winner = None
    for options in runs:
        budget = min(initial["maxExpandedTotal"], config["maxExpandedTotal"] - expanded)
        tries = min(initial["maxAttempts"], config["maxAttempts"] - attempts)
        if not budget or not tries:
            break
        req = dict(initial, **options, maxExpandedTotal=budget, maxAttempts=tries)
        prefer = trials[0]["unresolved"] if req.pop("retryUnresolvedFirst", False) else []
        if "searchGridMm" in req:
            req["rules"] = dict(initial["rules"], grid=req.pop("searchGridMm"))
        result = board_router.solve(board, req, prefer=prefer)
        spent = result["expansions"]
        log = result["attempts"]
        require(0 <= spent <= budget and spent == sum(a["expanded"] for a in log)
                and len(log) <= tries, "Routing effort exceeds allowance")
        expanded += spent
        attempts += len(log)
        trials.append(dict(
            options=options, preferred=prefer, gridMm=req["rules"]["grid"],
            allowance=dict(expansions=budget, attempts=tries),
            status=result["status"], expansions=spent, attempts=len(log),
            unresolved=result["unresolved"],
            blockedExits=sorted({a["exitPadId"] for a in log if "exitPadId" in a}),
            possiblePadContacts=result.get("possiblePadContacts", []),
        ))
        if result["status"] == "CANDIDATE":
            # Use the original policy, including all fixed contacts, priority
            # nets, transition permissions, plane masks and physical clearances.
            metrics = board_router.replay(board, initial, list(reversed(result["connections"])))
            require(metrics == result["metrics"], "Original-rule replay mismatch")
            winner = result
            break
        require(not result["connections"] and result["metrics"] is None, "Partial route escaped")
    limited = len(trials) < len(runs) or any(t["status"] == "INCOMPLETE" for t in trials)
    return dict(
        schema="easyeda-board-recovery-report/v1", planningOnly=True,
        sourceRevision=board["sourceRevision"], pcbUuid=board["pcbUuid"],
        status="CANDIDATE" if winner else ("INCOMPLETE" if limited else "BLOCKED"),
        expansions=expanded, attempts=attempts, trials=trials,
        maxExpandedTotal=config["maxExpandedTotal"], maxAttempts=config["maxAttempts"],
        selected=len(trials) - 1 if winner else None, plan=winner,
        replayedAgainstOriginal=bool(winner),
        scope="First complete offline candidate. Failed trials do not prove infeasibility. No EDA edits or electrical sign-off.",
    )


if __name__ == "__main__":
    sys.exit(board_router.execute(solve, __doc__))

"""Automation Task Runner CLI.

Invoked by the backend server or command line to execute browser tasks
against specific profile containers. Outputs structured JSON log lines to stdout.
"""

import argparse
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore", message=".*pin_memory.*")
warnings.filterwarnings("ignore", message=".*torch.quantize_per_tensor.*")

# Ensure automation root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Below the backend's priority, before any import starts a thread (see process_priority).
from engine.process_priority import lower_own_priority

lower_own_priority()

from tasks.facebook_warming import FacebookWarmingTask
from tasks.facebook_post import FacebookPostTask
from tasks.facebook_reel import FacebookReelTask
from tasks.facebook_comment import FacebookCommentTask
from tasks.facebook_preparation import FacebookPreparationTask
from tasks.facebook_page_info import FacebookPageInfoTask
from engine.brain_runtime import BrainRegistry
from engine.runtime_paths import automation_dir, profiles_dir
from engine import run_context
from preparation_result import write_result as write_preparation_result
from modules import build_publishing_pipeline


BRAINS_ROOT = automation_dir() / "brains"


# Mirrors backend PUBLICATION_STAGES: once any of these is reached, Post may have been sent.
_PUBLICATION_STAGES = {"publish_authorized", "publish_clicked", "verifying",
                       "pending_profile_verification", "published", "commenting"}


def _post_may_be_sent(task) -> bool:
    stages = {getattr(task, "current_stage", "")}
    stages.update(e.get("stage") for e in getattr(task, "stage_history", []) or [] if isinstance(e, dict))
    attempted = getattr(task, "publish_attempted", None)
    return bool(stages & _PUBLICATION_STAGES) or bool(callable(attempted) and attempted())


def main():
    parser = argparse.ArgumentParser(description="Isolated Browser Automation Runner")
    parser.add_argument("--profile", required=True, help="Profile ID (e.g. profile_001)")
    parser.add_argument("--task", required=True, choices=["warming", "preparation", "post", "reel", "comment", "page_info"], help="Task to execute")
    parser.add_argument("--caption", default="", help="Post caption (required for post/reel task)")
    parser.add_argument("--comment-link", default=None, help="Destination URL for first comment")
    parser.add_argument("--post-url", default=None, help="Target post URL for standalone comment task")
    parser.add_argument("--media", default=None, help="Path to media file")
    parser.add_argument("--scrolls", type=int, default=4, help="Scroll count for warming task")
    parser.add_argument("--warming-options", default=None, help="JSON passive browsing preferences")
    parser.add_argument("--preparation-mode", choices=["brief", "extended"], default="brief")
    parser.add_argument("--plan", help="page_info task: JSON file of the values to fill")
    parser.add_argument("--dry-run", action="store_true", help="page_info task: every editor up to Save, nothing saved")
    parser.add_argument("--context-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--brain-version",
        default=None,
        help="Pinned workflow Brain directory version (post/reel tasks)",
    )

    args = parser.parse_args()

    result = {
        "success": False,
        "status": "failed",
        "profile_id": args.profile,
        "task": args.task,
        "logs": [],
    }

    try:
        if args.context_stdin:
            run_context.load_from_stream(args.profile, sys.stdin)
        brain_package = None
        if args.task == "preparation":
            task = FacebookPreparationTask(profile_id=args.profile, mode=args.preparation_mode)
            success = task.run()
            result["success"] = success
            result["logs"] = task.logs
        elif args.task == "page_info":
            if not args.plan:
                print(json.dumps({"error": "Missing --plan for page_info task"}))
                sys.exit(1)
            with open(args.plan, "r", encoding="utf-8") as handle:
                values = json.load(handle)
            task = FacebookPageInfoTask(profile_id=args.profile, values=values, dry_run=args.dry_run)
            success = task.run()
            result["success"] = success
            result["logs"] = task.logs
        elif args.task == "warming":
            task = FacebookWarmingTask(profile_id=args.profile, scroll_count=args.scrolls,
                                       warming_options=json.loads(args.warming_options) if args.warming_options else None)
            success = task.run()
            result["success"] = success
            result["logs"] = task.logs
        elif args.task == "post":
            if not args.caption and not args.media:
                print(json.dumps({"error": "Missing --caption or --media for post task"}))
                sys.exit(1)
            brain_package = BrainRegistry(BRAINS_ROOT).resolve(
                "facebook_post",
                requested_version=args.brain_version,
            )
            task = FacebookPostTask(
                profile_id=args.profile,
                caption=args.caption,
                comment_link=args.comment_link,
                media_path=args.media,
                brain_package=brain_package,
            )
            task.log(
                "INFO",
                f"Pinned Brain {brain_package.brain_id} v{brain_package.version} "
                f"({brain_package.digest[:12]})",
            )
            orchestrator, context = build_publishing_pipeline(
                task,
                content_type="image" if args.media else "text",
                comment_text=args.comment_link,
            )
            pipeline_result = orchestrator.run(context)
            success = task.result_status == "published"
            result["success"] = success
            result["logs"] = task.logs
        elif args.task == "reel":
            if not args.media:
                print(json.dumps({"error": "Missing --media for reel task"}))
                sys.exit(1)
            brain_package = BrainRegistry(BRAINS_ROOT).resolve(
                "facebook_reel",
                requested_version=args.brain_version,
            )
            task = FacebookReelTask(
                profile_id=args.profile,
                video_path=args.media,
                caption=args.caption,
                comment_link=args.comment_link,
                brain_package=brain_package,
            )
            task.log(
                "INFO",
                f"Pinned Brain {brain_package.brain_id} v{brain_package.version} "
                f"({brain_package.digest[:12]})",
            )
            orchestrator, context = build_publishing_pipeline(
                task,
                content_type="reel",
                comment_text=args.comment_link,
            )
            pipeline_result = orchestrator.run(context)
            success = task.result_status == "published"
            result["success"] = success
            result["logs"] = task.logs
        elif args.task == "comment":
            if not args.comment_link:
                print(json.dumps({"error": "Missing --comment-link for comment task"}))
                sys.exit(1)
            task = FacebookCommentTask(
                profile_id=args.profile,
                comment_text=args.comment_link,
                post_url=args.post_url,
            )
            success = task.run()
            result["success"] = success
            result["logs"] = task.logs

        task_status = getattr(task, "result_status", "running")
        current_stage = getattr(task, "current_stage", "unknown")
        stage_history = getattr(task, "stage_history", [])

        if task_status == "running":
            task_status = "completed" if success else ("uncertain" if _post_may_be_sent(task) else "failed_before_publish")

        result["status"] = task_status
        result["current_stage"] = current_stage
        result["stage_history"] = stage_history
        result["error"] = getattr(task, "result_error", None)
        extra = getattr(task, "result_extra", {})
        if isinstance(extra, dict):
            result.update(extra)
        if getattr(task, "facebook_identity", None):
            result.setdefault("facebook_identity", task.facebook_identity)
        if isinstance(getattr(task, "account_snapshot", None), dict):
            result.setdefault("account_snapshot", task.account_snapshot)
        if "telemetry" not in result:
            telemetry = getattr(task, "telemetry", None)
            if telemetry is not None:
                try:
                    result["telemetry"] = telemetry.finalize(task_status)
                except Exception as exc:
                    task.log("WARN", f"Could not finalize runner telemetry: {exc}")
        result["post_url"] = result.get("post_url", None)
        result["post_url_verified_at"] = result.get("post_url_verified_at", None)
        result["post_match_confidence"] = result.get("post_match_confidence", None)
        evidence = getattr(task, "evidence", None)
        result["evidence_dir"] = getattr(evidence, "directory", None)
        if brain_package is not None:
            result["brain"] = brain_package.metadata()
        if "pipeline_result" in locals():
            result["pipeline"] = {
                "outcome": pipeline_result.outcome,
                "stopped_at": pipeline_result.stopped_at,
                "modules": {
                    module_id: {
                        "outcome": module_result.outcome,
                        "reason": module_result.reason,
                        "duration_ms": pipeline_result.module_durations_ms.get(module_id),
                    }
                    for module_id, module_result in pipeline_result.module_results.items()
                },
            }

        if args.task == 'preparation' and os.environ.get('AUTOMATION_PREPARATION_CONTEXT'):
            context = json.loads(os.environ['AUTOMATION_PREPARATION_CONTEXT'])
            if context['profile_id'] != args.profile:
                raise RuntimeError('Preparation result profile does not match its lease')
            write_preparation_result(profiles_dir(), context, result)
        print(json.dumps(result), flush=True)
        if result["status"] in ("uncertain", "needs_review"):
            sys.exit(2)
        sys.exit(0 if result["success"] else 1)

    except Exception as e:
        task_stage = getattr(task, "current_stage", "unknown") if "task" in locals() else "unknown"
        result["current_stage"] = task_stage
        result["stage_history"] = getattr(task, "stage_history", []) if "task" in locals() else []
        telemetry = getattr(task, "telemetry", None) if "task" in locals() else None
        # Invariant: If process failed after publish_clicked, status MUST be uncertain, never failed!
        if "task" in locals() and _post_may_be_sent(task):
            result["status"] = "uncertain"
            result["error"] = f"Fatal error after publish click: {e}"
            if telemetry is not None:
                try:
                    result["telemetry"] = telemetry.finalize(result["status"])
                except Exception:
                    pass
            print(json.dumps(result), flush=True)
            sys.exit(2)
        else:
            result["status"] = "failed_before_publish"
            result["error"] = str(e)
            if telemetry is not None:
                try:
                    result["telemetry"] = telemetry.finalize(result["status"])
                except Exception:
                    pass
            print(json.dumps(result), flush=True)
            sys.exit(1)


if __name__ == "__main__":
    main()

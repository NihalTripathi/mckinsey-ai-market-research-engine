from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional
from pathlib import Path
import gc
import json
import uuid

from orchestrator import run_research, model_to_dict

app = FastAPI(title="McKinsey AI Market Research & Strategy Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATUS_DIR = Path("storage") / "tracking"
STATUS_DIR.mkdir(parents=True, exist_ok=True)


def _save_tracking_state(tracking_id: str, payload: dict):
    path = STATUS_DIR / f"{tracking_id}.json"
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f)


def _load_tracking_state(tracking_id: str) -> Optional[dict]:
    path = STATUS_DIR / f"{tracking_id}.json"
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


class ResearchJobRequest(BaseModel):
    question: str
    geography: Optional[str] = None
    timeframe: Optional[str] = None
    industry: Optional[str] = None
    per_task: int = 1  # Keeps peak RAM under Render's 512 MB limit


class FeedbackRequest(BaseModel):
    job_id: str
    approved: bool
    comments: Optional[str] = ""


def _execute_research_job(tracking_id: str, req: ResearchJobRequest):
    try:
        result = run_research(
            question=req.question,
            geography=req.geography,
            timeframe=req.timeframe,
            industry=req.industry,
            per_task=1,  # Force 1 source per task so 512 MB RAM never overflows
        )
        _save_tracking_state(
            tracking_id,
            {
                "job_id": result["job_id"],
                "status": "completed",
                "plan": model_to_dict(result["plan"]),
                "report": model_to_dict(result["report"]),
                "pdf_path": str(result["pdf_path"]) if result["pdf_path"] else None,
            },
        )
    except Exception as exc:
        _save_tracking_state(
            tracking_id,
            {
                "job_id": tracking_id,
                "status": "failed",
                "detail": str(exc),
            },
        )
    finally:
        gc.collect()  # Free memory immediately after run


@app.get("/")
def health_check():
    return {"status": "online", "message": "AI Market Research API is running"}


@app.post("/api/research-jobs")
def create_and_run_job(req: ResearchJobRequest, background_tasks: BackgroundTasks):
    tracking_id = f"req_{uuid.uuid4().hex[:10]}"
    _save_tracking_state(tracking_id, {"job_id": tracking_id, "status": "running"})
    background_tasks.add_task(_execute_research_job, tracking_id, req)
    return {"job_id": tracking_id, "status": "running"}


@app.get("/api/research-jobs/{tracking_id}")
def get_job_status(tracking_id: str):
    job = _load_tracking_state(tracking_id)
    if not job:
        raise HTTPException(
            status_code=404,
            detail="Render free server restarted (512MB RAM limit). Please click Generate again.",
        )
    return job


@app.get("/api/research-jobs")
def list_jobs():
    jobs_dir = Path("storage") / "jobs"
    if not jobs_dir.exists():
        return {"jobs": []}

    jobs = []
    for summary_file in sorted(jobs_dir.glob("*/run_summary.json"), reverse=True):
        with summary_file.open("r", encoding="utf-8") as f:
            jobs.append(json.load(f))
    return {"jobs": jobs}


@app.get("/api/reports/{job_id}")
def get_job_report(job_id: str):
    job_dir = Path("storage") / "jobs" / job_id
    if not job_dir.exists():
        raise HTTPException(status_code=404, detail="Job ID nahi mila")

    def read_json_if_exists(filename: str):
        path = job_dir / filename
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)
        return None

    return {
        "job_id": job_id,
        "summary": read_json_if_exists("run_summary.json"),
        "plan": read_json_if_exists("plan.json"),
        "validated_evidence": read_json_if_exists("validated_evidence.json"),
        "report": read_json_if_exists("report.json"),
    }


@app.get("/api/reports/{job_id}/pdf")
def download_pdf(job_id: str):
    pdf_file = Path("storage") / "reports" / f"{job_id}.pdf"
    if not pdf_file.exists():
        raise HTTPException(status_code=404, detail="PDF file nahi mili")
    return FileResponse(path=pdf_file, filename=f"{job_id}_strategy_brief.pdf", media_type="application/pdf")


@app.post("/api/feedback")
def submit_feedback(req: FeedbackRequest):
    job_dir = Path("storage") / "jobs" / req.job_id
    if not job_dir.exists():
        raise HTTPException(status_code=404, detail="Job ID nahi mila")

    feedback_path = job_dir / "feedback.json"
    with feedback_path.open("w", encoding="utf-8") as f:
        json.dump(req.model_dump(), f, indent=2)
    return {"status": "saved", "job_id": req.job_id}
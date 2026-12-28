from fastapi import APIRouter, HTTPException, Request, Depends
from fastapi.responses import JSONResponse
from app.models.instance import LaunchRequest, InstanceResponse, InstanceFlagSubmitRequest
from app.services.instance_service import create_instance, get_instance, heartbeat_instance, update_instance_status
from app.services.validation_service import submit_flag
from app.api.deps import get_valid_instance

router = APIRouter(prefix="/instances", tags=["instances"])

from app.core.database import get_database
from app.api.admin import normalize_lab_id, has_permission
from app.api.auth import get_current_user
from app.core.limiter import limiter, get_user_objective_key

@router.post("/launch", response_model=InstanceResponse)
@limiter.limit("10/minute")
async def launch(req: LaunchRequest, request: Request, user: dict = Depends(get_current_user)):
    user_id = str(user["_id"])
    email = user.get("email", "").lower()
    role = user.get("role", "student")
    
    can_bypass = await has_permission(role, "Manage Labs")
    
    if not can_bypass:
        db = get_database()
        student_key = email if email else user_id.lower()
        normalized_lab = normalize_lab_id(req.lab_id)
        
        access_doc = await db.lab_access.find_one({
            "student_id": {"$in": [student_key, user_id.lower()]},
            "lab_id": normalized_lab
        })
        
        settings = await db.settings.find_one({"_id": "platform_settings"})
        default_access = settings.get("default_lab_access", "Allowed") if settings else "Allowed"
        
        permission = access_doc.get("permission") if access_doc else default_access
        
        if permission != "Allowed":
            raise HTTPException(status_code=403, detail="You do not have permission to access this lab.")

        variant_doc = await db.variant_access.find_one({
            "student_id": {"$in": [student_key, user_id.lower()]},
            "lab_id": normalized_lab,
            "variant_id": req.variant_id,
            "permission": {"$ne": "Allowed"},
        })
        if variant_doc:
            raise HTTPException(status_code=403, detail="You do not have permission to access this variant.")

    instance = await create_instance(user_id, req.lab_id, req.variant_id)
    return InstanceResponse(**instance)

@router.post("/{instance_id}/heartbeat")
async def heartbeat(instance_id: str, instance: dict = Depends(get_valid_instance)):
    # get_valid_instance already checked ownership and existence/status
    instance_id = instance["instance_id"]
    updated_instance = await heartbeat_instance(instance_id)
    if not updated_instance:
        raise HTTPException(status_code=404, detail="Instance not found")
    return {"status": "ok", "instance_status": updated_instance.get("status")}

from pydantic import BaseModel

class EventRequest(BaseModel):
    type: str

@router.post("/{instance_id}/event")
async def handle_event(instance_id: str, req: EventRequest, instance: dict = Depends(get_valid_instance)):
    instance_id = instance["instance_id"]
    if req.type == "abandon":
        await update_instance_status(instance_id, "ABANDONED")
    return {"status": "ok"}

class LegacyFlagSubmitRequest(BaseModel):
    flag: str
    instance_id: str

@router.post("/{instance_id}/submit-flag")
@limiter.limit("20/minute")
@limiter.limit("5/minute", key_func=get_user_objective_key)
async def submit_instance_flag(request: Request, instance_id: str, req: InstanceFlagSubmitRequest, instance: dict = Depends(get_valid_instance)):
    # Use the verified instance_id from the dependency
    valid_id = instance["instance_id"]
    if instance_id != valid_id:
        raise HTTPException(status_code=403, detail="Instance ID mismatch")

    objective_id = req.objective_id
    if not objective_id:
        db = get_database()
        fresh_instance = await db.instances.find_one({"instance_id": valid_id})
        records = (fresh_instance or instance).get("state", {}).get("flag_records", [])
        matching = [r for r in records if r.get("flag_value", "").strip() == req.flag.strip()]
        if len(matching) == 1:
            objective_id = matching[0].get("objective_id")
        elif len(records) == 1:
            objective_id = records[0].get("objective_id")
        else:
            return JSONResponse(status_code=400, content={"success": False, "error": f"Objective not specified or multiple matching objectives found (found {len(matching)} matching in {len(records)} records)."})


    success, message, all_solved = await submit_flag(valid_id, objective_id, req.flag)
    if success:
        if all_solved:
            await update_instance_status(valid_id, "SOLVED")
        return {"success": True, "message": message}
    return JSONResponse(status_code=400, content={"success": False, "error": message})


@router.post("/submit_flag")
@limiter.limit("20/minute")
async def legacy_submit_flag(request: Request, req: LegacyFlagSubmitRequest, instance: dict = Depends(get_valid_instance)):
    valid_id = instance["instance_id"]
    if req.instance_id != valid_id:
        raise HTTPException(status_code=403, detail="Instance ID mismatch")
    
    records = instance.get("state", {}).get("flag_records", [])
    matching = [r for r in records if r.get("flag_value", "").strip() == req.flag.strip()]
    
    if len(matching) != 1:
        return JSONResponse(status_code=400, content={"success": False, "error": "Invalid flag."})

    success, message, all_solved = await submit_flag(valid_id, matching[0].get("objective_id", ""), req.flag)
    if success:
        if all_solved:
            await update_instance_status(valid_id, "SOLVED")
        return {"success": True, "message": message}
    return JSONResponse(status_code=400, content={"success": False, "error": message})

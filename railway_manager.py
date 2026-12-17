import json
import requests
from flask import current_app

from backend.auth import log_activity
from backend.console_manager import console_manager
from backend.models import DeploymentRecord, Project, ProviderCredential, db, utcnow
from backend.security import get_vault


def _graphql_request(token: str, query: str, variables: dict | None = None) -> tuple[bool, str, dict]:
    api_url = current_app.config["RAILWAY_API_URL"]
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    try:
        resp = requests.post(
            api_url,
            json={"query": query, "variables": variables or {}},
            headers=headers,
            timeout=25,
        )
    except requests.RequestException as exc:
        return False, f"Network error contacting Railway API: {exc}", {}

    try:
        payload = resp.json()
    except ValueError:
        return False, f"Railway API returned invalid JSON (HTTP {resp.status_code}).", {}

    if resp.status_code == 401:
        return False, "Railway API token is invalid or expired.", {}
    if resp.status_code >= 400 and not payload.get("errors"):
        return False, f"Railway API HTTP {resp.status_code} error.", {}

    if payload.get("errors"):
        msg = "; ".join(err.get("message", "Unknown Railway error") for err in payload["errors"])
        return False, f"Railway GraphQL error: {msg}", payload

    return True, "", payload.get("data") or {}


def get_railway_credential(user) -> tuple[ProviderCredential | None, str]:
    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="railway").first()
    if not cred:
        return None, ""
    token = get_vault().decrypt(cred.encrypted_token)
    return cred, token


def connect_railway(user, api_token: str) -> tuple[bool, str, dict]:
    token = (api_token or "").strip()
    if not token:
        return False, "Railway API token is required.", {}

    query = """
    query RailwayMe {
      me {
        id
        name
        email
      }
    }
    """
    ok, err, data = _graphql_request(token, query)
    if not ok:
        return False, err, {}

    me = data.get("me") or {}
    label = me.get("email") or me.get("name") or me.get("id") or "Railway Account"

    encrypted = get_vault().encrypt(token)
    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="railway").first()
    if cred:
        cred.encrypted_token = encrypted
        cred.account_label = label
        cred.metadata_json = json.dumps(me)
    else:
        cred = ProviderCredential(
            user_id=user.id,
            provider="railway",
            encrypted_token=encrypted,
            account_label=label,
            metadata_json=json.dumps(me),
        )
        db.session.add(cred)
    db.session.commit()
    log_activity(user.id, "RAILWAY_CONNECTED", f"Connected Railway account ({label})")
    return True, f"Connected Railway account: {label}", {"account_label": label}


def disconnect_railway(user) -> tuple[bool, str]:
    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="railway").first()
    if not cred:
        return False, "No Railway connection found."
    db.session.delete(cred)
    db.session.commit()
    log_activity(user.id, "RAILWAY_DISCONNECTED", "Disconnected Railway account")
    return True, "Railway disconnected."


def list_railway_projects(user) -> tuple[bool, str, list[dict]]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway is not connected. Add your Railway API token in Settings first.", []

    query = """
    query RailwayProjects {
      projects(first: 50) {
        edges {
          node {
            id
            name
            environments {
              edges {
                node {
                  id
                  name
                }
              }
            }
            services {
              edges {
                node {
                  id
                  name
                }
              }
            }
          }
        }
      }
    }
    """
    ok, err, data = _graphql_request(token, query)
    if not ok:
        return False, err, []

    results = []
    edges = ((data.get("projects") or {}).get("edges")) or []
    for edge in edges:
        node = edge.get("node") or {}
        envs = [
            {"id": e["node"]["id"], "name": e["node"]["name"]}
            for e in ((node.get("environments") or {}).get("edges") or [])
            if e.get("node")
        ]
        services = [
            {"id": s["node"]["id"], "name": s["node"]["name"]}
            for s in ((node.get("services") or {}).get("edges") or [])
            if s.get("node")
        ]
        results.append({
            "id": node.get("id"),
            "name": node.get("name"),
            "environments": envs,
            "services": services,
        })
    return True, "", results


def link_project_to_railway(
    project: Project,
    user,
    railway_project_id: str,
    railway_project_name: str,
    railway_service_id: str,
    railway_service_name: str,
    railway_environment_id: str,
) -> tuple[bool, str]:
    if not railway_project_id or not railway_service_id or not railway_environment_id:
        return False, "Railway project, service, and environment IDs are all required."

    project.railway_project_id = railway_project_id
    project.railway_project_name = railway_project_name or railway_project_id
    project.railway_service_id = railway_service_id
    project.railway_service_name = railway_service_name or railway_service_id
    project.railway_environment_id = railway_environment_id
    project.runtime_provider = "railway"
    db.session.commit()

    log_activity(
        user.id,
        "RAILWAY_LINKED",
        f"Linked project '{project.name}' to Railway service '{project.railway_service_name}'",
        project.id,
    )
    return True, f"Linked to Railway service '{project.railway_service_name}'."


def _fetch_latest_deployment(token: str, project: Project) -> tuple[bool, str, dict | None]:
    if not project.railway_project_id or not project.railway_service_id or not project.railway_environment_id:
        return False, "No Railway service is linked to this project.", None

    query = """
    query LatestDeployment($input: DeploymentListInput!) {
      deployments(input: $input, first: 1) {
        edges {
          node {
            id
            status
            createdAt
          }
        }
      }
    }
    """
    variables = {
        "input": {
            "projectId": project.railway_project_id,
            "serviceId": project.railway_service_id,
            "environmentId": project.railway_environment_id,
        }
    }
    ok, err, data = _graphql_request(token, query, variables)
    if not ok:
        return False, err, None

    edges = ((data.get("deployments") or {}).get("edges")) or []
    if not edges:
        return True, "", None
    return True, "", edges[0].get("node")


def _map_railway_status(railway_status: str) -> str:
    st = (railway_status or "").upper()
    if st in {"SUCCESS", "ACTIVE"}:
        return "RUNNING"
    if st in {"BUILDING", "DEPLOYING", "INITIALIZING", "QUEUED", "WAITING"}:
        return "DEPLOYING"
    if st in {"RESTARTING"}:
        return "RESTARTING"
    if st in {"FAILED", "CRASHED"}:
        return "ERROR"
    if st in {"SLEEPING", "REMOVED", "SKIPPED", "CANCELED", "CANCELLED"}:
        return "STOPPED"
    return "STOPPED"


def sync_project_railway_status(project: Project, user) -> tuple[bool, str]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway token missing."

    ok, err, dep = _fetch_latest_deployment(token, project)
    if not ok:
        project.last_error = err
        db.session.commit()
        return False, err

    if dep:
        project.railway_deployment_id = dep.get("id")
        mapped = _map_railway_status(dep.get("status", ""))
        project.status = mapped
        if mapped != "RUNNING":
            project.started_at = None
        db.session.commit()
    return True, ""


def deploy_or_start_service(project: Project, user) -> tuple[bool, str]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway is not connected."
    if not project.railway_service_id or not project.railway_environment_id:
        return False, "Select a Railway project, service, and environment in Settings first."

    mutation = """
    mutation DeployService($serviceId: String!, $environmentId: String!) {
      serviceInstanceDeployV2(serviceId: $serviceId, environmentId: $environmentId)
    }
    """
    variables = {
        "serviceId": project.railway_service_id,
        "environmentId": project.railway_environment_id,
    }
    ok, err, data = _graphql_request(token, mutation, variables)
    if not ok:
        # Fallback to v1 mutation name if v2 is unavailable on account
        fallback_mutation = """
        mutation DeployServiceLegacy($serviceId: String!, $environmentId: String!) {
          serviceInstanceDeploy(serviceId: $serviceId, environmentId: $environmentId)
        }
        """
        ok, err, data = _graphql_request(token, fallback_mutation, variables)
        if not ok:
            project.status = "ERROR"
            project.last_error = err
            db.session.commit()
            console_manager.emit_log(project.id, project.project_uid, err, level="ERROR", source="railway")
            return False, err

    dep_id = data.get("serviceInstanceDeployV2") or data.get("serviceInstanceDeploy")
    if isinstance(dep_id, str):
        project.railway_deployment_id = dep_id
    project.status = "DEPLOYING"
    project.started_at = utcnow()
    project.last_error = None
    db.session.add(
        DeploymentRecord(
            project_id=project.id,
            provider="railway",
            external_id=project.railway_deployment_id,
            status="DEPLOYING",
            summary=f"Triggered Railway deployment for {project.railway_service_name}",
        )
    )
    db.session.commit()

    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Triggered Railway deployment for service '{project.railway_service_name}'.",
        level="SUCCESS",
        source="railway",
    )
    log_activity(user.id, "RAILWAY_DEPLOY", f"Deployed Railway service '{project.railway_service_name}'", project.id)
    return True, "Railway deployment triggered."


def stop_railway_service(project: Project, user) -> tuple[bool, str]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway is not connected."

    ok, err, dep = _fetch_latest_deployment(token, project)
    if not ok:
        return False, err
    if not dep:
        return False, "No active Railway deployment found to stop."

    mutation = """
    mutation StopDeployment($id: String!) {
      deploymentStop(id: $id)
    }
    """
    ok, err, _ = _graphql_request(token, mutation, {"id": dep["id"]})
    if not ok:
        console_manager.emit_log(project.id, project.project_uid, err, level="ERROR", source="railway")
        return False, err

    project.status = "STOPPED"
    project.started_at = None
    db.session.commit()
    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Stopped Railway deployment {dep['id']}.",
        level="WARNING",
        source="railway",
    )
    log_activity(user.id, "RAILWAY_STOP", f"Stopped Railway deployment {dep['id']}", project.id)
    return True, "Railway deployment stopped."


def restart_railway_service(project: Project, user) -> tuple[bool, str]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway is not connected."

    ok, err, dep = _fetch_latest_deployment(token, project)
    if not ok:
        return False, err
    if not dep:
        return deploy_or_start_service(project, user)

    mutation = """
    mutation RestartDeployment($id: String!) {
      deploymentRestart(id: $id)
    }
    """
    ok, err, _ = _graphql_request(token, mutation, {"id": dep["id"]})
    if not ok:
        console_manager.emit_log(project.id, project.project_uid, err, level="ERROR", source="railway")
        return False, err

    project.status = "RESTARTING"
    project.started_at = utcnow()
    db.session.commit()
    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Restart requested for Railway deployment {dep['id']}.",
        level="INFO",
        source="railway",
    )
    log_activity(user.id, "RAILWAY_RESTART", f"Restarted Railway deployment {dep['id']}", project.id)
    return True, "Railway deployment restart requested."


def fetch_railway_logs(project: Project, user, limit: int = 100) -> tuple[bool, str, list[dict]]:
    _, token = get_railway_credential(user)
    if not token:
        return False, "Railway is not connected.", []

    dep_id = project.railway_deployment_id
    if not dep_id:
        ok, err, dep = _fetch_latest_deployment(token, project)
        if not ok:
            return False, err, []
        if not dep:
            return False, "No Railway deployment found for this service.", []
        dep_id = dep["id"]
        project.railway_deployment_id = dep_id
        db.session.commit()

    query = """
    query DeploymentLogs($deploymentId: String!, $limit: Int) {
      deploymentLogs(deploymentId: $deploymentId, limit: $limit) {
        timestamp
        message
        severity
      }
    }
    """
    ok, err, data = _graphql_request(token, query, {"deploymentId": dep_id, "limit": limit})
    if not ok:
        return False, err, []

    logs = data.get("deploymentLogs") or []
    for item in logs:
        sev = (item.get("severity") or "INFO").upper()
        level = "ERROR" if sev in {"ERR", "ERROR", "FATAL"} else "WARNING" if sev == "WARN" else "INFO"
        console_manager.emit_log(
            project.id,
            project.project_uid,
            item.get("message") or "",
            level=level,
            source="railway",
            timestamp=item.get("timestamp"),
        )
    return True, "", logs
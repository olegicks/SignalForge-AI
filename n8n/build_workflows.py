"""Build the n8n workflow exports in n8n/workflows/ (n8n 2.x export format).

The JSON files are committed so they can be imported directly; this script keeps them
reviewable and consistent. Run it after changing a workflow here:

    python n8n/build_workflows.py
"""

import json
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent / "workflows"

API = "={{ $env.SIGNALFORGE_API_URL }}"
INTERNAL_CRED = {"httpHeaderAuth": {"id": "SfInternalApi001", "name": "SignalForge internal API"}}
DAILY_ID, ERROR_ID = "SfDailyPipeline1", "SfErrorHandler01"
RUN_ID = "$('Create run record').first().json.body.run_id"


def nid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"signalforge/{name}"))


def http(
    name: str,
    method: str,
    path: str,
    pos: list[int],
    *,
    body: str | None = None,
    full: bool = False,
    retries: int = 3,
    on_error: str | None = None,
    timeout: int = 120_000,
) -> dict:
    params: dict = {
        "method": method,
        "url": f"{API}{path}",
        "authentication": "genericCredentialType",
        "genericAuthType": "httpHeaderAuth",
        "options": {"timeout": timeout},
    }
    if body is not None:
        params.update({"sendBody": True, "specifyBody": "json", "jsonBody": body})
    if full:
        # Keep the status code and don't fail on 409, so "already ran today" is a normal path.
        params["options"]["response"] = {"response": {"fullResponse": True, "neverError": True}}
    node = {
        "parameters": params,
        "id": nid(name),
        "name": name,
        "type": "n8n-nodes-base.httpRequest",
        "typeVersion": 4.2,
        "position": pos,
        "credentials": INTERNAL_CRED,
        "retryOnFail": True,
        "maxTries": retries,
        "waitBetweenTries": 5000,
    }
    if on_error:
        node["onError"] = on_error
    return node


def code(name: str, js: str, pos: list[int], *, each: bool = False) -> dict:
    params = {"jsCode": js}
    if each:
        params["mode"] = "runOnceForEachItem"
    return {
        "parameters": params,
        "id": nid(name),
        "name": name,
        "type": "n8n-nodes-base.code",
        "typeVersion": 2,
        "position": pos,
    }


def condition(name: str, left: str, right: object, kind: str, pos: list[int]) -> dict:
    return {
        "parameters": {
            "conditions": {
                "options": {"caseSensitive": False, "leftValue": "", "typeValidation": "loose"},
                "conditions": [
                    {
                        "id": nid(f"{name}-cond"),
                        "leftValue": left,
                        "rightValue": right,
                        "operator": {"type": kind, "operation": "equals"},
                    }
                ],
                "combinator": "and",
            },
            "options": {},
        },
        "id": nid(name),
        "name": name,
        "type": "n8n-nodes-base.if",
        "typeVersion": 2,
        "position": pos,
    }


def to(*targets: str) -> list[list[dict]]:
    return [[{"node": t, "type": "main", "index": 0} for t in targets]]


def branches(true_target: str | None, false_target: str | None) -> list[list[dict]]:
    return [
        [{"node": true_target, "type": "main", "index": 0}] if true_target else [],
        [{"node": false_target, "type": "main", "index": 0}] if false_target else [],
    ]


# --- daily pipeline ----------------------------------------------------------------------------

COLLECT_NEWS_JS = r"""// Shape the RSS items for the scoring endpoint. A failed or empty feed still yields one item
// (the backend also fetches news itself and filters everything), so the loop never stalls.
const ticker = $('Loop over tickers').first().json.ticker;
const news = $input.all()
  .map((i) => i.json)
  .filter((n) => n && n.title && n.link && !n.error)
  .slice(0, 40)
  .map((n) => ({
    title: n.title,
    link: n.link,
    isoDate: n.isoDate ?? null,
    pubDate: n.pubDate ?? null,
    source: typeof n.source === 'object' && n.source ? (n.source._ ?? null) : (n.source ?? null),
    contentSnippet: n.contentSnippet ?? null,
  }));
return [{ json: { ticker, news } }];"""

VALIDATE_JS = r"""// Check the scoring endpoint's answer before it counts. A wrong shape or an out-of-range value
// is recorded as a problem for this ticker (sent to the finish step) and the loop carries on.
const r = $json;
const problems = [];
if (typeof r.ticker !== 'string') problems.push('missing ticker');
if (typeof r.ok !== 'boolean') problems.push('missing ok flag');
const inRange = (p) => p === null || p === undefined || (typeof p === 'number' && p >= 0 && p <= 1);
if (r.ok === true) {
  if (!['outperform', 'underperform', 'neutral', null, undefined].includes(r.relative_signal)) {
    problems.push(`bad relative_signal ${r.relative_signal}`);
  }
  if (!inRange(r.p_outperform_7d) || !inRange(r.p_calibrated_7d)) problems.push('probability out of range');
  if (!Number.isInteger(r.input_tokens) || !Number.isInteger(r.output_tokens)) problems.push('bad token counts');
}
const ticker = r.ticker ?? $('Loop over tickers').item.json.ticker;
return {
  json: {
    ticker,
    valid: problems.length === 0,
    ok: r.ok === true && problems.length === 0,
    error: problems.length ? `${ticker}: invalid response (${problems.join(', ')})` : (r.error ?? null),
    relative_signal: r.relative_signal ?? null,
    p_outperform_7d: r.p_outperform_7d ?? null,
    input_tokens: r.input_tokens ?? 0,
    output_tokens: r.output_tokens ?? 0,
  },
};"""

SUMMARY_JS = r"""const run = $json;
const summary = [
  `SignalForge run ${run.run_id} (${run.trading_date}): ${run.status}`,
  `tickers ok ${run.tickers_processed}, failed ${run.tickers_failed}`,
  `tokens ${run.input_tokens} in / ${run.output_tokens} out / ${run.embedding_tokens} embedding`,
  `estimated cost $${Number(run.est_cost_usd).toFixed(4)}`,
].join('\n');
return [{ json: { ...run, summary } }];"""

FINISH_BODY = (
    "={{ JSON.stringify({ embedding_tokens: $('Embed new news and signals').first().json.tokens"
    " ?? 0, errors: $('Validate response').all().filter((i) => !i.json.valid)"
    ".map((i) => i.json.error) }) }}"
)

daily_nodes = [
    {
        "parameters": {
            "rule": {"interval": [{"field": "cronExpression", "expression": "15 7 * * 1-5"}]}
        },
        "id": nid("schedule"),
        "name": "Weekdays 07:15 (Europe/Vienna)",
        "type": "n8n-nodes-base.scheduleTrigger",
        "typeVersion": 1.2,
        "position": [0, 0],
    },
    {
        "parameters": {},
        "id": nid("manual"),
        "name": "Run manually",
        "type": "n8n-nodes-base.manualTrigger",
        "typeVersion": 1,
        "position": [0, 200],
    },
    http(
        "Create run record",
        "POST",
        "/internal/runs",
        [240, 100],
        body="={{ JSON.stringify({ orchestrator: 'n8n' }) }}",
        full=True,
    ),
    condition("Run claimed?", "={{ $json.statusCode }}", 200, "number", [480, 100]),
    {
        "parameters": {},
        "id": nid("already"),
        "name": "Already ran today (409): stop",
        "type": "n8n-nodes-base.noOp",
        "typeVersion": 1,
        "position": [720, 260],
    },
    http("Get watchlist", "GET", "/internal/watchlist", [720, 0]),
    {
        "parameters": {"batchSize": 1, "options": {}},
        "id": nid("loop"),
        "name": "Loop over tickers",
        "type": "n8n-nodes-base.splitInBatches",
        "typeVersion": 3,
        "position": [960, 0],
    },
    {
        "parameters": {"url": "={{ $json.rss_url }}", "options": {}},
        "id": nid("rss"),
        "name": "Fetch news (Google News RSS)",
        "type": "n8n-nodes-base.rssFeedRead",
        "typeVersion": 1.1,
        "position": [1200, 140],
        "alwaysOutputData": True,
        "onError": "continueRegularOutput",
        "retryOnFail": True,
        "maxTries": 2,
        "waitBetweenTries": 3000,
    },
    code("Collect news", COLLECT_NEWS_JS, [1440, 140]),
    http(
        "Score ticker",
        "POST",
        f"/internal/runs/{{{{ {RUN_ID} }}}}/tickers/{{{{ $json.ticker }}}}/score",
        [1680, 140],
        body="={{ JSON.stringify({ news: $json.news }) }}",
        retries=2,
        on_error="continueRegularOutput",
        timeout=180_000,
    ),
    code("Validate response", VALIDATE_JS, [1920, 140], each=True),
    {
        "parameters": {"resume": "timeInterval", "amount": 2, "unit": "seconds"},
        "id": nid("ratelimit"),
        "name": "Rate limit (2 s)",
        "type": "n8n-nodes-base.wait",
        "typeVersion": 1.1,
        "position": [2160, 140],
        "webhookId": nid("ratelimit-webhook"),
    },
    http("Evaluate matured signals", "POST", "/internal/evaluate", [1200, -160], body="{}"),
    http(
        "Embed new news and signals",
        "POST",
        "/internal/embed",
        [1440, -160],
        body="{}",
        on_error="continueRegularOutput",
    ),
    http(
        "Finish run record",
        "POST",
        f"/internal/runs/{{{{ {RUN_ID} }}}}/finish",
        [1680, -160],
        body=FINISH_BODY,
    ),
    code("Run summary", SUMMARY_JS, [1920, -160]),
]

daily_connections = {
    "Weekdays 07:15 (Europe/Vienna)": {"main": to("Create run record")},
    "Run manually": {"main": to("Create run record")},
    "Create run record": {"main": to("Run claimed?")},
    "Run claimed?": {"main": branches("Get watchlist", "Already ran today (409): stop")},
    "Get watchlist": {"main": to("Loop over tickers")},
    # splitInBatches v3: output 0 = done, output 1 = next batch.
    "Loop over tickers": {
        "main": branches("Evaluate matured signals", "Fetch news (Google News RSS)")
    },
    "Fetch news (Google News RSS)": {"main": to("Collect news")},
    "Collect news": {"main": to("Score ticker")},
    "Score ticker": {"main": to("Validate response")},
    "Validate response": {"main": to("Rate limit (2 s)")},
    "Rate limit (2 s)": {"main": to("Loop over tickers")},
    "Evaluate matured signals": {"main": to("Embed new news and signals")},
    "Embed new news and signals": {"main": to("Finish run record")},
    "Finish run record": {"main": to("Run summary")},
}

daily = {
    "id": DAILY_ID,
    "name": "SignalForge daily pipeline",
    "nodes": daily_nodes,
    "connections": daily_connections,
    "active": False,
    "settings": {
        "executionOrder": "v1",
        "timezone": "Europe/Vienna",
        "errorWorkflow": ERROR_ID,
        "saveManualExecutions": True,
        "callerPolicy": "workflowsFromSameOwner",
    },
    "pinData": {},
    "tags": [],
    "meta": {"templateCredsSetupCompleted": False},
}

# --- error workflow ----------------------------------------------------------------------------

TRIGGER = "$('Error Trigger').first().json"
MESSAGE = (
    f"={{{{ `SignalForge pipeline FAILED\\nworkflow: ${{{TRIGGER}.workflow.name}}"
    f"\\nnode: ${{{TRIGGER}.execution.lastNodeExecuted}}"
    f"\\nerror: ${{{TRIGGER}.execution.error.message}}"
    f"\\nexecution: ${{{TRIGGER}.execution.url ?? ''}}` }}}}"
)

error_nodes = [
    {
        "parameters": {},
        "id": nid("error-trigger"),
        "name": "Error Trigger",
        "type": "n8n-nodes-base.errorTrigger",
        "typeVersion": 1,
        "position": [0, 0],
    },
    http(
        "Mark run failed",
        "POST",
        "/internal/runs/fail-latest",
        [240, 0],
        body=(
            "={{ JSON.stringify({ error: `n8n: ${$json.execution.lastNodeExecuted}: "
            "${$json.execution.error.message}`.slice(0, 3900) }) }}"
        ),
        on_error="continueRegularOutput",
    ),
    condition("Alert via Telegram?", "={{ $env.ALERT_CHANNEL }}", "telegram", "string", [480, -100]),
    condition("Alert via email?", "={{ $env.ALERT_CHANNEL }}", "email", "string", [480, 120]),
    {
        "parameters": {
            "chatId": "={{ $env.TELEGRAM_CHAT_ID }}",
            "text": MESSAGE,
            "additionalFields": {},
        },
        "id": nid("telegram"),
        "name": "Send Telegram alert",
        "type": "n8n-nodes-base.telegram",
        "typeVersion": 1.2,
        "position": [720, -120],
        "credentials": {"telegramApi": {"id": "SfTelegramBot001", "name": "Telegram bot"}},
        "webhookId": nid("telegram-webhook"),
    },
    {
        "parameters": {
            "fromEmail": "={{ $env.ALERT_EMAIL_FROM }}",
            "toEmail": "={{ $env.ALERT_EMAIL_TO }}",
            "subject": "SignalForge pipeline failed",
            "emailFormat": "text",
            "text": MESSAGE,
            "options": {},
        },
        "id": nid("email"),
        "name": "Send email alert",
        "type": "n8n-nodes-base.emailSend",
        "typeVersion": 2.1,
        "position": [720, 100],
        "credentials": {"smtp": {"id": "SfSmtpAlerts0001", "name": "SMTP alerts"}},
        "webhookId": nid("email-webhook"),
    },
]

error_connections = {
    "Error Trigger": {"main": to("Mark run failed")},
    "Mark run failed": {"main": to("Alert via Telegram?", "Alert via email?")},
    "Alert via Telegram?": {"main": branches("Send Telegram alert", None)},
    "Alert via email?": {"main": branches("Send email alert", None)},
}

error = {
    "id": ERROR_ID,
    "name": "SignalForge error handler",
    "nodes": error_nodes,
    "connections": error_connections,
    "active": False,
    "settings": {"executionOrder": "v1", "timezone": "Europe/Vienna"},
    "pinData": {},
    "tags": [],
    "meta": {"templateCredsSetupCompleted": False},
}

WORKFLOWS = {"daily-pipeline.json": daily, "error-handler.json": error}

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for filename, workflow in WORKFLOWS.items():
        (OUT / filename).write_text(json.dumps(workflow, indent=2) + "\n", encoding="utf-8")
        print(f"wrote n8n/workflows/{filename} ({len(workflow['nodes'])} nodes)")

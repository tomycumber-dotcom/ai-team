import json
import os
import urllib.request
from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

rules_path = ".ai/SUPERVISOR_RULES.md"
rules = open(rules_path, "r", encoding="utf-8").read() if os.path.exists(rules_path) else ""

event_name = os.environ.get("EVENT_NAME", "")
manual_prompt = os.environ.get("MANUAL_PROMPT", "")
issue_number = os.environ.get("ISSUE_NUMBER", "")
pr_number = os.environ.get("PR_NUMBER", "")
repo = os.environ.get("REPO", "")
gh_token = os.environ.get("GITHUB_TOKEN", "")

context_prompt = manual_prompt or f"حدث في المستودع: {event_name} | Issue: {issue_number} | PR: {pr_number}"

full_prompt = f"""أنت المشرف الرئيسي على المستودع {repo}.
قواعد الإشراف:
{rules}

المطلوب:
{context_prompt}
"""

response = client.models.generate_content(
    model="gemini-helium",
    contents=full_prompt,
)
reply_text = response.text or "لم يقم المشرف بإرجاع نص."

target_number = pr_number or issue_number
if target_number and repo and gh_token:
    url = f"https://api.github.com/repos/{repo}/issues/{target_number}/comments"
    payload = json.dumps({"body": reply_text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {gh_token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        print("Comment posted, status:", resp.status)
else:
    print(reply_text)

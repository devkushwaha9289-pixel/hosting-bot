import os
import shutil
import subprocess
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request, send_file

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100MB upload limit

ACCESS_KEY = os.getenv("ACCESS_KEY", "VILLAGEESMS-FAM")  # khali = koi password nahi
BUILD_TIMEOUT = 15 * 60
JOBS = {}  # job_id -> {status, msg, apk, log, dir}

PAGE = """
<!doctype html>
<html lang="hi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>APK Generator</title>
<style>
  body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;
       display:flex;justify-content:center;padding:24px;margin:0}
  .card{background:#1e293b;border-radius:14px;padding:24px;max-width:460px;width:100%}
  h1{margin-top:0;font-size:22px}
  input,button{width:100%;padding:12px;margin-top:12px;border-radius:8px;
       border:1px solid #334155;background:#0f172a;color:#e2e8f0;font-size:15px;box-sizing:border-box}
  button{background:#3b82f6;border:none;font-weight:600;cursor:pointer}
  button:disabled{opacity:.5}
  #status{margin-top:16px;white-space:pre-wrap;font-size:14px}
  a{color:#60a5fa}
</style>
</head>
<body>
<div class="card">
  <h1>Android Studio → APK</h1>
  <p>Apne project ka ZIP upload karo (<code>gradlew</code> hona chahiye).</p>
  <input type="file" id="file" accept=".zip">
  {% if need_key %}<input type="password" id="key" placeholder="Access key">{% endif %}
  <button id="go" onclick="startBuild()">APK Banao</button>
  <div id="status"></div>
</div>
<script>
async function startBuild(){
  const f=document.getElementById('file').files[0];
  const st=document.getElementById('status'), btn=document.getElementById('go');
  if(!f){st.textContent='Pehle ZIP chuno.';return;}
  const fd=new FormData(); fd.append('project',f);
  const k=document.getElementById('key'); if(k) fd.append('key',k.value);
  btn.disabled=true; st.textContent='Upload ho raha hai...';
  const r=await fetch('/build',{method:'POST',body:fd});
  const d=await r.json();
  if(!r.ok){st.textContent=d.error;btn.disabled=false;return;}
  const t=setInterval(async()=>{
    const s=await (await fetch('/status/'+d.job)).json();
    st.textContent=s.msg;
    if(s.status==='done'){
      clearInterval(t);btn.disabled=false;
      st.innerHTML='Ho gaya! <a href="/download/'+d.job+'">APK download karo</a>';
    } else if(s.status==='error'){
      clearInterval(t);btn.disabled=false;
      st.innerHTML='Build fail. <a href="/log/'+d.job+'">Log dekho</a>';
    }
  },3000);
}
</script>
</body>
</html>
"""


def safe_extract(zip_path: Path, dest: Path):
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not str((dest / name).resolve()).startswith(str(dest)):
                raise ValueError("Unsafe zip file")
        z.extractall(dest)


def find_root(base: Path):
    for p in [base, *base.rglob("*")]:
        if p.is_dir() and (p / "gradlew").exists():
            return p
    return None


def run_build(job_id: str, zip_path: Path, work: Path):
    job = JOBS[job_id]
    try:
        job["msg"] = "ZIP extract ho raha hai..."
        src = work / "src"
        src.mkdir()
        safe_extract(zip_path, src)

        root = find_root(src)
        if not root:
            raise RuntimeError("gradlew file nahi mili. Poora project ZIP karo.")
        (root / "gradlew").chmod(0o755)

        job["msg"] = "Build chal raha hai (2-10 min)..."
        proc = subprocess.run(
            [str(root / "gradlew"), "assembleDebug", "--no-daemon", "--console=plain"],
            cwd=root, capture_output=True, text=True, timeout=BUILD_TIMEOUT,
        )
        log_file = work / "build_log.txt"
        log_file.write_text((proc.stdout + proc.stderr)[-30000:])
        job["log"] = str(log_file)

        apks = list(root.rglob("outputs/apk/debug/*.apk"))
        if proc.returncode != 0 or not apks:
            raise RuntimeError("Build fail hua.")

        final = work / apks[0].name
        shutil.copy(apks[0], final)
        shutil.rmtree(src, ignore_errors=True)
        job["apk"] = str(final)
        job["status"], job["msg"] = "done", "Build complete!"
    except subprocess.TimeoutExpired:
        job["status"], job["msg"] = "error", "Build timeout ho gaya."
    except Exception as e:
        job["status"], job["msg"] = "error", f"Error: {e}"


@app.get("/")
def index():
    return render_template_string(PAGE, need_key=bool(ACCESS_KEY))


@app.post("/build")
def build():
    if ACCESS_KEY and request.form.get("key") != ACCESS_KEY:
        return jsonify(error="Galat access key."), 403
    f = request.files.get("project")
    if not f or not f.filename.lower().endswith(".zip"):
        return jsonify(error="Sirf .zip file upload karo."), 400

    job_id = uuid.uuid4().hex[:12]
    work = Path(tempfile.mkdtemp(prefix=f"job_{job_id}_"))
    zip_path = work / "project.zip"
    f.save(zip_path)

    JOBS[job_id] = {"status": "running", "msg": "Start ho raha hai...", "dir": str(work)}
    threading.Thread(target=run_build, args=(job_id, zip_path, work), daemon=True).start()
    return jsonify(job=job_id)


@app.get("/status/<job_id>")
def status(job_id):
    j = JOBS.get(job_id)
    if not j:
        return jsonify(status="error", msg="Job nahi mila."), 404
    return jsonify(status=j["status"], msg=j["msg"])


@app.get("/download/<job_id>")
def download(job_id):
    j = JOBS.get(job_id)
    if not j or "apk" not in j:
        return "APK ready nahi hai.", 404
    return send_file(j["apk"], as_attachment=True)


@app.get("/log/<job_id>")
def log(job_id):
    j = JOBS.get(job_id)
    if not j or "log" not in j:
        return "Log nahi mila.", 404
    return send_file(j["log"], mimetype="text/plain")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)

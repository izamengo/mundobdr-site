#!/usr/bin/env python3
"""Read the three DJZEZE Drive folders and publish a static JSON index.

This script only invokes rclone's listing command. It never creates links,
changes sharing permissions, downloads file contents, or edits Drive files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote


CATEGORIES = (
    ("PAGO", "PAGO"),
    ("PENDENTE", "PENDENTE"),
    ("PENDENTE_MONTADO", "PENDENTE_MONTADO"),
)
GOOGLE_SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
DANGLING_MIME = GOOGLE_SHORTCUT_MIME + ".dangling"
DANGLING_NOTICE = re.compile(r'\bDangling shortcut (".*") detected\s*$')
GOOGLE_DOC_URLS = {
    "application/vnd.google-apps.document": "https://docs.google.com/document/d/{file_id}/edit",
    "application/vnd.google-apps.spreadsheet": "https://docs.google.com/spreadsheets/d/{file_id}/edit",
    "application/vnd.google-apps.presentation": "https://docs.google.com/presentation/d/{file_id}/edit",
    "application/vnd.google-apps.form": "https://docs.google.com/forms/d/{file_id}/viewform",
}


def read_env_file(path: Path) -> dict[str, str]:
    """Read simple KEY=value settings without an extra Python dependency."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"Configuração inválida na linha {line_number} de {path}")
        key, raw_value = line.split("=", 1)
        key = key.strip()
        parsed = shlex.split(raw_value, comments=True, posix=True)
        value = parsed[0] if parsed else ""
        values[key] = value
    return values


def get_config() -> dict[str, str]:
    config_path = Path(os.environ.get(
        "DJZEZE_CONFIG",
        str(Path.home() / ".config" / "djzeze" / "config.env"),
    )).expanduser()
    config = read_env_file(config_path)
    config.update(os.environ)
    config.setdefault("RCLONE_REMOTE", "Gdrive")
    config.setdefault("DJZEZE_ROOT", "DJZEZE")
    config.setdefault("RCLONE_BIN", "rclone")
    config.setdefault("GITHUB_BRANCH", "main")
    config.setdefault("GIT_AUTHOR_NAME", "DJZEZE Atualizador")
    config.setdefault("GIT_AUTHOR_EMAIL", "djzeze-bot@users.noreply.github.com")
    return config


def run_command(args: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"código {result.returncode}"
        raise RuntimeError(f"Falha ao executar {' '.join(args[:3])}: {detail}")
    return result


def rclone_supports_original(rclone_bin: str) -> bool:
    """Request OrigID when supported. The Drive backend can return a composite ID."""
    try:
        help_result = run_command([rclone_bin, "lsjson", "--help"], check=False)
    except OSError:
        return False
    return "--original" in (help_result.stdout + help_result.stderr)


def item_file_id(item: dict) -> str:
    raw_id = str(item.get("ID") or "").strip()
    if not raw_id:
        raise ValueError(f"O item {item.get('Path') or item.get('Name')!r} não trouxe ID do Drive")

    # For shortcuts, some rclone versions encode the target ID first and the
    # shortcut ID second, separated by a tab. OrigID may be composite too.
    target_id = raw_id.split("\t", 1)[0].strip()
    if not target_id:
        raise ValueError(f"ID de destino vazio para {item.get('Name')!r}")

    # If a shortcut is still listed as a shortcut and rclone gave only its
    # shortcut ID, fail closed rather than publishing a potentially wrong URL.
    mime_type = str(item.get("MimeType") or "")
    if mime_type == GOOGLE_SHORTCUT_MIME and "\t" not in raw_id:
        raise ValueError(
            f"O rclone não resolveu o atalho {item.get('Name')!r}. "
            "Confirme se o remote não está configurado com --drive-skip-shortcuts."
        )
    return target_id


def make_drive_url(file_id: str, mime_type: str) -> str:
    encoded_id = quote(file_id, safe="")
    if mime_type in GOOGLE_DOC_URLS:
        return GOOGLE_DOC_URLS[mime_type].format(file_id=encoded_id)
    # The download endpoint is for binary Drive files. It still enforces the
    # existing Drive permissions and may show Google's confirmation page for
    # large files.
    return f"https://drive.google.com/uc?export=download&id={encoded_id}"


def list_category(
    rclone_bin: str,
    remote: str,
    root_folder: str,
    category: str,
    use_original_flag: bool,
) -> tuple[list[dict], list[str]]:
    """List usable files and collect names from notices for a private report."""
    remote_name = remote.rstrip(":")
    relative_folder = "/".join(
        part.strip("/") for part in (root_folder, category) if part.strip("/")
    )
    remote_path = f"{remote_name}:{relative_folder}"
    args = [
        rclone_bin,
        "lsjson",
        "--recursive",
        "--files-only",
        "--no-modtime",
        "--drive-skip-shortcuts=false",
        "--drive-skip-dangling-shortcuts",
        "--log-level=NOTICE",
        "--use-json-log=false",
    ]
    if remote_name == "Gdrive":
        # Override the Plex root for this process only, as in the successful lsf test.
        args.extend(["--drive-root-folder-id", "root", "--drive-team-drive="])
    if use_original_flag:
        args.append("--original")
    args.append(remote_path)
    result = run_command(args)
    try:
        items = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"O rclone retornou JSON inválido para {remote_path}") from exc
    if not isinstance(items, list):
        raise RuntimeError(f"A resposta do rclone para {remote_path} não é uma lista")

    # Filtering is done by rclone. A notice may contain only the basename,
    # so it must never be used to remove a different file with the same name.
    notices = [m.group(1) for line in result.stderr.splitlines()
               if (m := DANGLING_NOTICE.search(line))]
    records = []
    for item in items:
        if not isinstance(item, dict):
            raise RuntimeError(f"Item inválido na listagem de {remote_path}")
        if item.get("IsDir"):
            continue
        mime_type = str(item.get("MimeType") or "")
        # Defensive check for backends that still emit a marked, dangling entry.
        if mime_type == DANGLING_MIME:
            quoted = json.dumps(item.get("Name") or item.get("Path") or "sem nome", ensure_ascii=False)
            if quoted not in notices:
                notices.append(quoted)
            continue
        file_id = item_file_id(item)
        name = str(item.get("Name") or Path(str(item.get("Path") or "arquivo")).name)
        records.append({
            "name": name,
            "category": category,
            "url": make_drive_url(file_id, mime_type),
        })
    return records, notices


def collect_files(config: dict[str, str]) -> tuple[list[dict], list[str]]:
    rclone_bin = config["RCLONE_BIN"]
    remote = config["RCLONE_REMOTE"].strip()
    root_folder = config["DJZEZE_ROOT"].strip("/")
    if not remote or not root_folder:
        raise ValueError("Configure RCLONE_REMOTE e DJZEZE_ROOT")
    if shutil.which(rclone_bin) is None and not Path(rclone_bin).is_file():
        raise FileNotFoundError(
            f"Não encontrei o rclone em {rclone_bin!r}. Configure RCLONE_BIN com o caminho completo."
        )

    use_original_flag = rclone_supports_original(rclone_bin)
    files: list[dict] = []
    ignored: list[str] = []
    for category, _label in CATEGORIES:
        print(f"Consultando {category}...", flush=True)
        found, notices = list_category(rclone_bin, remote, root_folder, category, use_original_flag)
        print(f"{category}: {len(found)} arquivo(s) | {len(notices)} aviso(s) de atalho quebrado", flush=True)
        files.extend(found)
        ignored.extend(f"{category}\t{name}" for name in sorted(notices))
    files.sort(key=lambda item: (item["name"].casefold(), item["category"], item["url"]))
    return files, ignored


def replace_text(path: Path, text: str) -> None:
    """Swap complete files atomically. NamedTemporaryFile uses owner-only permissions."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}-", delete=False
    )
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_shortcut_report(ignored: list[str]) -> Path:
    """Keep just the last complete scan outside the checkout, including zero notices."""
    path = Path.home() / ".local" / "state" / "djzeze" / "atalhos_quebrados.log"
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    lines = [f"Última leitura completa em {now}", f"Avisos de atalho quebrado: {len(ignored)}",
             "Pasta\tNome do atalho", *ignored]
    replace_text(path, "\n".join(lines) + "\n")
    return path


def write_json(data_path: Path, files: list[dict]) -> bool:
    payload = {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "files": files,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    old_content = data_path.read_text(encoding="utf-8") if data_path.exists() else None

    # Keep the JSON stable when the Drive listing has not changed. This avoids
    # unnecessary GitHub commits and deployments on every scheduled run.
    if old_content:
        try:
            old_data = json.loads(old_content)
            if old_data.get("files") == files:
                payload["generatedAt"] = old_data.get("generatedAt")
                encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                if encoded == old_content:
                    return False
        except (json.JSONDecodeError, AttributeError):
            pass

    replace_text(data_path, encoded)
    return old_content != encoded


def publish_json(repo_root: Path, data_path: Path, branch: str, author_name: str, author_email: str) -> None:
    try:
        relative_path = data_path.relative_to(repo_root)
    except ValueError as exc:
        raise ValueError("O arquivo JSON precisa ficar dentro do repositório do site") from exc
    if not (repo_root / ".git").is_dir():
        raise RuntimeError(f"Não encontrei um repositório Git em {repo_root}")

    run_command(["git", "-C", str(repo_root), "add", "--", str(relative_path)])
    staged = run_command(
        ["git", "-C", str(repo_root), "diff", "--cached", "--quiet", "--", str(relative_path)],
        check=False,
    )
    if staged.returncode == 1:
        run_command([
            "git", "-C", str(repo_root),
            "-c", f"user.name={author_name}",
            "-c", f"user.email={author_email}",
            "commit", "--only", "-m", "Atualiza lista de arquivos DJZEZE", "--", str(relative_path),
        ])
    elif staged.returncode != 0:
        raise RuntimeError(f"git diff retornou código {staged.returncode}")

    # Pull/rebase first so unrelated website edits made on GitHub are retained.
    run_command(["git", "-C", str(repo_root), "pull", "--rebase", "origin", branch])
    run_command(["git", "-C", str(repo_root), "push", "origin", f"HEAD:refs/heads/{branch}"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Atualiza a lista estática de arquivos DJZEZE")
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="Gera djzeze/arquivos.json sem criar commit nem enviar ao GitHub",
    )
    args = parser.parse_args()

    try:
        config = get_config()
        repo_root = Path(__file__).resolve().parents[1]
        data_path = repo_root / "djzeze" / "arquivos.json"
        files, ignored = collect_files(config)
        report_path = write_shortcut_report(ignored)
        changed = write_json(data_path, files)
        print(f"Total: {len(files)} arquivo(s)")
        print(f"Avisos de atalho quebrado: {len(ignored)} | Relatório local: {report_path}")
        print(f"Dados: {data_path}")
        if args.no_push:
            print("Modo sem envio ao GitHub. Nenhuma permissão do Drive foi alterada.")
            return 0
        publish_json(
            repo_root,
            data_path,
            config["GITHUB_BRANCH"],
            config["GIT_AUTHOR_NAME"],
            config["GIT_AUTHOR_EMAIL"],
        )
        if changed:
            print("Lista atualizada e enviada ao GitHub.")
        else:
            print("A lista não mudou. Nenhum commit novo foi criado.")
        print("Apenas listagem do Drive foi executada. Nenhuma permissão foi alterada.")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

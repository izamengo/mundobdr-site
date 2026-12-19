#!/usr/bin/env python3
"""Read the three DJZEZE Drive folders and publish a static JSON index.

This script only invokes rclone's listing command. It never creates links,
changes sharing permissions, downloads file contents, or edits Drive files.
"""

from __future__ import annotations

import argparse
import json
import os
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
    """Use --original when available to request the target object's ID."""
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
    # shortcut ID second, separated by a tab. --original, when supported,
    # normally returns the target ID directly. Splitting is safe for both.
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
) -> list[dict]:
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
    ]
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

    records = []
    for item in items:
        if not isinstance(item, dict) or item.get("IsDir"):
            continue
        mime_type = str(item.get("MimeType") or "")
        file_id = item_file_id(item)
        name = str(item.get("Name") or Path(str(item.get("Path") or "arquivo")).name)
        records.append({
            "name": name,
            "category": category,
            "url": make_drive_url(file_id, mime_type),
        })
    return records


def collect_files(config: dict[str, str]) -> list[dict]:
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
    for category, _label in CATEGORIES:
        found = list_category(rclone_bin, remote, root_folder, category, use_original_flag)
        print(f"{category}: {len(found)} arquivo(s)")
        files.extend(found)
    files.sort(key=lambda item: (item["name"].casefold(), item["category"], item["url"]))
    return files


def write_json(data_path: Path, files: list[dict]) -> bool:
    data_path.parent.mkdir(parents=True, exist_ok=True)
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

    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=data_path.parent, prefix=".arquivos-", suffix=".tmp", delete=False
    ) as temp_file:
        temp_file.write(encoded)
        temp_path = Path(temp_file.name)
    temp_path.replace(data_path)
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
            "commit", "-m", "Atualiza lista de arquivos DJZEZE",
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
        files = collect_files(config)
        changed = write_json(data_path, files)
        print(f"Total: {len(files)} arquivo(s)")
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

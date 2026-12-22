#!/usr/bin/env python3
"""DJZEZE 2.0.0. Read three Drive folders and publish only an encrypted catalog.

This script only invokes rclone's listing command. It never creates links,
changes sharing permissions, downloads file contents, or edits Drive files.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    raise SystemExit("Falta a biblioteca de criptografia. No Ubuntu, instale python3-cryptography e use /usr/bin/python3.")

# Envelope v2 is shared with app.js. Only the public salt, random nonce and
# authenticated ciphertext are written to the repository. No password hash.
AAD = b"mundobdr.com/djzeze/v2"
ITERATIONS = 1_000_000
CATALOG = "djzeze/arquivos.json"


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


def b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def unb64(value: str, length: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Campo inválido no catálogo protegido.")
    raw = base64.b64decode(value, validate=True)
    if b64(raw) != value or (length is not None and len(raw) != length):
        raise ValueError("Formato inválido no catálogo protegido.")
    return raw


def check_catalog(payload: dict) -> dict:
    if (not isinstance(payload, dict) or payload.get("schemaVersion") != 1
            or not isinstance(payload.get("files"), list)):
        raise ValueError("Formato incorreto da lista. A cópia local foi preservada.")
    for entry in payload["files"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("name"), str)
                or not entry["name"] or entry.get("category") not in dict(CATEGORIES)
                or not isinstance(entry.get("url"), str)):
            raise ValueError("A lista contém uma entrada inválida.")
        link = urlparse(entry["url"])
        if link.scheme != "https" or link.netloc not in ("drive.google.com", "docs.google.com"):
            raise ValueError("Encontrei um link que não é do Google Drive ou do Google Docs.")
    return payload


def derive_key(password: str, salt: bytes) -> bytes:
    secret = unicodedata.normalize("NFC", password).encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", secret, salt, ITERATIONS, dklen=32)


def encode_catalog(payload: dict, salt: bytes, key: bytes) -> str:
    raw = json.dumps(check_catalog(payload), ensure_ascii=False, separators=(",", ":")).encode()
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, raw, AAD)
    envelope = {"schemaVersion": 2, "salt": b64(salt), "iv": b64(nonce), "ciphertext": b64(ciphertext)}
    return json.dumps(envelope, separators=(",", ":")) + "\n"


def parse_envelope(text: str) -> dict:
    obj = json.loads(text)
    if (not isinstance(obj, dict) or obj.get("schemaVersion") != 2
            or set(obj) != {"schemaVersion", "salt", "iv", "ciphertext"}
            or json.dumps(obj, separators=(",", ":")) + "\n" != text):
        raise ValueError("A lista ainda não está protegida ou seu formato é inválido. Use --definir-senha antes de publicar.")
    unb64(obj["salt"], 16)
    unb64(obj["iv"], 12)
    return obj


def decode_catalog(text: str, key: bytes) -> dict:
    obj = parse_envelope(text)
    try:
        raw = AESGCM(key).decrypt(unb64(obj["iv"], 12), unb64(obj["ciphertext"]), AAD)
    except InvalidTag as exc:
        raise ValueError("A senha ou chave não corresponde ao catálogo, ou os dados foram alterados.") from exc
    return check_catalog(json.loads(raw))


def key_path(salt: bytes) -> Path:
    # Separate keys allow atomic changes of password without invalidating the
    # current list if the replacement is interrupted.
    return Path.home() / ".config" / "djzeze" / "chaves" / (salt.hex() + ".key")


def store_key(salt: bytes, key: bytes) -> None:
    path = key_path(salt)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    replace_text(path, b64(key) + "\n")


def load_key(salt: bytes) -> bytes:
    path = key_path(salt)
    if not path.exists():
        raise ValueError("Chave local ausente. Use --restaurar-chave e digite a senha atual no terminal.")
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError("A chave precisa ser um arquivo privado do usuário atual, com permissão 600.")
    return unb64(path.read_text(encoding="ascii").strip(), 32)


def ask_password(prompt: str) -> str:
    if not sys.stdin.isatty():
        raise ValueError("Use um terminal interativo para digitar a senha em sigilo.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return unicodedata.normalize("NFC", getpass.getpass(prompt))
        except getpass.GetPassWarning as exc:
            raise ValueError("O terminal não permite ocultar a senha. Abra uma sessão SSH interativa.") from exc


def configure_password(path: Path, restore: bool = False) -> None:
    raw = path.read_text(encoding="utf-8")
    obj = json.loads(raw)
    if isinstance(obj, dict) and obj.get("schemaVersion") == 1 and not restore:
        payload = check_catalog(obj)
    else:
        salt = unb64(parse_envelope(raw)["salt"], 16)
        key = derive_key(ask_password("Senha atual do catálogo: "), salt)
        payload = decode_catalog(raw, key)
        if restore:
            store_key(salt, key)
            print("Chave local restaurada. Nenhum dado foi enviado.")
            return
    print(f"Lista local validada com {len(payload['files'])} arquivo(s).")
    print("Escolha uma senha longa, exclusiva para o catálogo. Guarde-a em seu gerenciador de senhas.")
    password = ask_password("Nova senha do catálogo (pelo menos 16 caracteres): ")
    if len(password.strip()) < 16:
        raise ValueError("Escolha uma senha com pelo menos 16 caracteres.")
    if password != ask_password("Repita a nova senha: "):
        raise ValueError("As senhas não coincidem. A lista atual foi preservada.")
    salt = os.urandom(16)
    key = derive_key(password, salt)
    protected = encode_catalog(payload, salt, key)
    if decode_catalog(protected, key) != payload:
        raise ValueError("Falha na verificação da cópia protegida.")
    store_key(salt, key)
    if load_key(salt) != key:
        raise ValueError("Não foi possível confirmar a gravação da chave local.")
    replace_text(path, protected)
    print(f"Catálogo protegido com {len(payload['files'])} arquivo(s). Nada foi enviado ao GitHub.")


def load_protected(text: str) -> tuple[dict, bytes, bytes]:
    salt = unb64(parse_envelope(text)["salt"], 16)
    key = load_key(salt)
    return decode_catalog(text, key), salt, key


def publish(repo: Path, config: dict[str, str], expected: str) -> None:
    """Publish only the checked envelope, never arbitrary local changes or history."""
    def git(*cmd: str) -> str:
        return run_command(["git", "-C", str(repo), *cmd]).stdout.rstrip("\n")

    payload, salt, key = load_protected(expected)
    if not payload["files"]:
        raise ValueError("A lista está vazia. Confira as três pastas antes de publicar.")
    branch = config["GITHUB_BRANCH"]
    if not (repo / ".git").is_dir() or git("branch", "--show-current") != branch:
        raise ValueError("Verifique a cópia local do site e a branch configurada.")
    if git("diff", "--cached", "--name-only"):
        raise ValueError("Existem mudanças preparadas manualmente no Git. Nenhum envio foi feito.")
    git("fetch", "--no-tags", "origin", "refs/heads/" + branch)
    remote = git("rev-parse", "FETCH_HEAD")
    head = git("rev-parse", "HEAD")
    if remote != head:
        if git("merge-base", remote, head) == head:
            git("merge", "--ff-only", remote)
        else:
            # Allow a retry only for a single encrypted catalog commit created
            # over this exact remote revision. Never push a chain of local commits.
            if (git("show", "-s", "--format=%P", head) != remote
                    or git("diff", "--name-only", remote, head) != CATALOG):
                raise ValueError("O histórico local divergiu do GitHub. Nenhum envio foi feito.")
            previous = git("show", f"{head}:{CATALOG}") + "\n"
            if unb64(parse_envelope(previous)["salt"], 16) != salt:
                raise ValueError("Há um envio pendente com outra senha. Confira o histórico antes de publicar.")
            decode_catalog(previous, key)
    if (repo / CATALOG).read_text(encoding="utf-8") != expected:
        raise ValueError("A lista mudou durante a atualização. Nenhum envio foi feito.")
    if git("diff", "--name-only", "--", CATALOG):
        git("-c", "user.name=" + config["GIT_AUTHOR_NAME"], "-c", "user.email=" + config["GIT_AUTHOR_EMAIL"],
            "commit", "--only", "-m", "Atualiza o catálogo protegido DJZEZE", "--", CATALOG)
    head = git("rev-parse", "HEAD")
    if head == remote:
        print("O catálogo protegido já está atualizado no GitHub.")
        return
    # Authenticate the exact staged content before sending any objects.
    if git("show", f"{head}:{CATALOG}") + "\n" != expected:
        raise ValueError("O conteúdo do commit não corresponde ao catálogo protegido. Envio cancelado.")
    if git("diff", "--name-only", remote, head) != CATALOG:
        raise ValueError("Há arquivos adicionais no envio. Confira o repositório.")
    git("push", "origin", f"{head}:refs/heads/{branch}")
    print("Catálogo protegido enviado ao GitHub.")


def execute(args: argparse.Namespace, repo: Path) -> None:
    data_path = repo / CATALOG
    if data_path.is_symlink():
        raise ValueError("O caminho da lista precisa apontar diretamente para o arquivo.")
    if args.definir_senha or args.restaurar_chave:
        configure_password(data_path, args.restaurar_chave)
        return
    config = get_config()
    text = data_path.read_text(encoding="utf-8")
    payload, salt, key = load_protected(text)
    if not args.publicar_atual:
        files, ignored = collect_files(config)
        report = write_shortcut_report(ignored)
        print(f"Avisos de atalho quebrado: {len(ignored)} | Relatório local: {report}")
        if not files and payload["files"]:
            raise ValueError("Leitura vazia. O catálogo anterior foi preservado.")
        if files != payload["files"]:
            payload = {"schemaVersion": 1, "files": files,
                       "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
            text = encode_catalog(payload, salt, key)
            if decode_catalog(text, key) != payload:
                raise ValueError("Falha na validação do catálogo.")
            replace_text(data_path, text)
    print(f"Total: {len(payload['files'])} arquivo(s) no catálogo protegido.")
    if args.publicar or args.publicar_atual:
        publish(repo, config, text)
    else:
        print("Cópia local protegida. Nenhum envio ao GitHub.")


def main() -> int:
    parser = argparse.ArgumentParser(description="DJZEZE 2.0.0 | Catálogo protegido do Google Drive")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--definir-senha", action="store_true",
                       help="Protege a lista local ou troca a senha, sem nova leitura nem envio")
    group.add_argument("--restaurar-chave", action="store_true",
                       help="Recria a chave local usando a senha do catálogo já protegido")
    group.add_argument("--no-push", action="store_true", help="Atualiza somente a cópia local protegida (padrão)")
    group.add_argument("--publicar-atual", action="store_true", help="Publica a lista protegida já testada, sem consultar o Drive")
    group.add_argument("--publicar", action="store_true", help="Atualiza pelo Drive e publica somente o catálogo protegido")
    args = parser.parse_args()
    try:
        lock = Path.home() / ".local" / "state" / "djzeze" / "atualizacao.lock"
        lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with lock.open("a") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Uma atualização já está em andamento.")
                return 0
            execute(args, Path(__file__).resolve().parents[1])
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, EOFError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Operação interrompida.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

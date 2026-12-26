import ast
import functools
import textwrap
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
API = BACKEND / "app" / "api"
RUNTIME = BACKEND / "app" / "runtime"
TRANSCRIPTION = BACKEND / "app" / "transcription"


def _backend_files() -> list[Path]:
    return [*sorted((BACKEND / "app").rglob("*.py")), BACKEND / "main.py"]


def _api_files() -> list[Path]:
    files = sorted(API.rglob("*.py"))
    assert files, f"{_rel(API)} 底下沒有程式：api 搬家的話，跟著改這個測試的 API"
    return files


@functools.cache
def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _module_name(path: Path) -> str:
    parts = path.relative_to(BACKEND).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _nodes_by_function(tree: ast.Module) -> Iterator[tuple[str | None, ast.AST]]:
    def visit(node: ast.AST, function: str | None) -> Iterator[tuple[str | None, ast.AST]]:
        for child in ast.iter_child_nodes(node):
            yield function, child
            yield from visit(child, child.name
                             if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                             else function)

    yield from visit(tree, None)


_ImportStatement = tuple[int, str | None, list[str]]


def _imports(path: Path) -> Iterator[_ImportStatement]:
    module = _module_name(path).split(".")
    package = module if path.name == "__init__.py" else module[:-1]
    for function, node in _nodes_by_function(_tree(path)):
        if isinstance(node, ast.Import):
            yield node.lineno, function, [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = package[:len(package) - node.level + 1]
                base = ".".join([*anchor, node.module] if node.module else anchor)
            else:
                base = node.module or ""
            yield (node.lineno, function,
                   [base, *(f"{base}.{alias.name}" for alias in node.names)])


def _matching_nodes(files: list[Path], predicate: Callable[[ast.AST], bool]) -> list[str]:
    return sorted({
        f"  {_rel(path)}:{node.lineno}  {ast.unparse(node)}"
        for path in files
        for node in ast.walk(_tree(path))
        if predicate(node)})


_UPLOADS_DIR_NAMES = frozenset({"TEMP_UPLOADS_DIR"})
_UPLOADS_DIR_ATTRS = frozenset({"temp_uploads_path", "temp_uploads_dir"})


def _mentions_uploads_dir(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Name) and n.id in _UPLOADS_DIR_NAMES
        or isinstance(n, ast.Attribute) and n.attr in _UPLOADS_DIR_ATTRS
        for n in ast.walk(node))


def _joined_parts(node: ast.AST) -> list[ast.expr]:
    """f-string 與 ``+`` 常用在 log 訊息，算進來會誤判。經過別名或 helper 參數的拼接也看不到，靠 review。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return [node.left, node.right]
    if not isinstance(node, ast.Call):
        return []
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "joinpath":
        return [func.value, *node.args]
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if name in ("join", "Path", "PurePath"):
        return list(node.args)
    return []


def _joins_uploads_dir_with_a_name(node: ast.AST) -> bool:
    parts = _joined_parts(node)
    return any(
        _mentions_uploads_dir(part)
        and any(not (isinstance(other, ast.Constant) and isinstance(other.value, str))
                for other in parts[:i] + parts[i + 1:])
        for i, part in enumerate(parts))


def test_api_joins_upload_filenames_only_through_resolve_upload_path():
    violations = _matching_nodes(_api_files(), _joins_uploads_dir_with_a_name)
    assert not violations, (
        "api 把 temp_uploads 的路徑直接和檔名接起來：\n" + "\n".join(violations) + "\n"
        "前端送來的檔名帶 `..` 或絕對路徑時，接出來的路徑會指到 temp_uploads 外面，"
        "請求就能讀到、刪到使用者其他的檔案，包括音檔。改用 backend/app/utils/paths.py 的 "
        "resolve_upload_path(filename, TEMP_UPLOADS_DIR)：它只接受單純檔名，並保留 Docker 模式"
        "的 GPU worker 共用上傳檔所需的相對路徑。")


class _ExceptSite(NamedTuple):
    path: str
    function: str | None
    caught: str


USER_FACING_ERRORS = {
    "UnsafeUploadFilenameError": (
        ("backend/app/utils/paths.py",),
        "訊息固定是 UNSAFE_UPLOAD_FILENAME_MESSAGE，不帶檔名"),
    "MissingUploadError": (
        ("backend/app/utils/paths.py",),
        "訊息固定是 MISSING_UPLOAD_MESSAGE，不帶檔名"),
    "UnsupportedModelError": (
        ("backend/app/provider/registry.py",),
        "訊息是固定句子，只帶請求自己送來的供應商與模型名稱"),
    "UnsupportedInputError": (
        ("backend/app/provider/registry.py",),
        "UnsupportedModelError 的子類別，訊息一樣是固定句子"),
    "PlaintextApiKeyError": (
        ("backend/app/services/api_keys.py",),
        "訊息固定是 PLAINTEXT_API_KEY_MESSAGE，不帶金鑰（#16 Q8b）"),
    "LocalNotReady": (
        ("backend/app/transcription/local/weights.py", "backend/app/transcription/local/device_menu.py"),
        "訊息是固定句子，只帶顯卡名稱、驅動與 PyTorch 的版本號、缺少的模型權重的 repo 名稱、"
        "匯入不了的套件或模組名稱，以及裝置選單上的裝置（顯卡與 CPU 的型號、記憶體總量的 GB 數）"
        "（#11、#262、#311、#406）；PyTorch 與套件的原始錯誤不放進訊息"),
    "SpeakerNameTaken": (
        ("backend/app/repositories/correction_repository.py",),
        "訊息是固定句子，只帶同一個任務裡已經用了這個名稱的說話者編號與它的名稱，都是使用者自己在這個"
        "任務裡看得到的內容（#359）"),
}

FORWARDING_HANDLERS = {
    _ExceptSite("backend/app/api/model_manager.py", "check_provider_ready", "ValueError"):
        "設定頁的「測試」刻意把供應商回報的原因（例如金鑰無效、缺模型權重）給使用者看："
        "使用者按測試，就是要知道為什麼還不能轉錄",
}

_LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})

_CURRENT_EXCEPTION_READERS = frozenset({
    ("traceback", "format_exc"), ("traceback", "format_exception"),
    ("traceback", "format_exception_only"), ("sys", "exc_info"), ("sys", "exception")})


def _is_log_call(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in _LOG_METHODS
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger")


def _reads_current_exception(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and (node.func.value.id, node.func.attr) in _CURRENT_EXCEPTION_READERS)


def _is_true_or_false(node: ast.AST) -> bool:
    return (isinstance(node, ast.Compare)
            or isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
            or isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "isinstance")


def _exception_names(types: Iterable[ast.expr]) -> list[str]:
    return [t.attr if isinstance(t, ast.Attribute) else ast.unparse(t) for t in types]


def _exception_groups(trees: Iterable[ast.Module]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for tree in trees:
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
                for target in node.targets:
                    groups.setdefault(ast.unparse(target), []).extend(_exception_names(node.value.elts))
    return groups


def _caught(handler: ast.ExceptHandler, groups: dict[str, list[str]]) -> list[str]:
    if handler.type is None:
        return []
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return [name for caught in _exception_names(types) for name in groups.get(caught, [caught])]


def _forwarding_statements(handler: ast.ExceptHandler) -> set[ast.stmt]:
    found: set[ast.stmt] = set()

    def is_the_exception(node: ast.AST | None) -> bool:
        return isinstance(node, ast.Name) and node.id == handler.name

    def visit(node: ast.AST, statement: ast.stmt) -> None:
        if isinstance(node, ast.stmt):
            statement = node
        if is_the_exception(node) or _reads_current_exception(node):
            found.add(statement)
        elif isinstance(node, ast.Raise):
            if node.exc and not is_the_exception(node.exc):
                visit(node.exc, statement)
        elif not (_is_log_call(node) or _is_true_or_false(node)
                  or isinstance(node, ast.ExceptHandler) and node.name == handler.name):
            for child in ast.iter_child_nodes(node):
                visit(child, statement)

    for statement in handler.body:
        visit(statement, statement)
    return found


def _forwarded_exceptions(rel: str, tree: ast.Module,
                          groups: dict[str, list[str]]) -> Iterator[tuple[_ExceptSite, ast.stmt]]:
    """看不到、要靠 review 的：在 helper 裡接住例外再把文字傳回來（例如 GeminiClient.test_connection），
    以及 ``@app.exception_handler`` 這類不經 except 拿到的例外。FORWARDING_HANDLERS 放行整個 except，
    同一個 except 之後加的轉述也會一起放行。
    """
    for function, node in _nodes_by_function(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = _caught(node, groups)
        if caught and all(name in USER_FACING_ERRORS for name in caught):
            continue
        site = _ExceptSite(rel, function, ast.unparse(node.type) if node.type else "")
        for statement in _forwarding_statements(node):
            yield site, statement


def test_api_never_puts_caught_exceptions_in_responses():
    violations: set[str] = set()
    forwarding: set[_ExceptSite] = set()
    groups = _exception_groups(_tree(path) for path in _api_files())
    for path in _api_files():
        for site, statement in _forwarded_exceptions(_rel(path), _tree(path), groups):
            forwarding.add(site)
            if site not in FORWARDING_HANDLERS:
                violations.add(f"  {site.path}:{statement.lineno}  "
                               f"{ast.unparse(statement).splitlines()[0]}")
    assert not violations, (
        "api 把接到的例外放進了回應（HTTP 的 detail，或回傳、送給前端的內容）：\n"
        + "\n".join(sorted(violations)) + "\n"
        "例外的文字可能帶著明文 API 金鑰、SQL 參數（例如轉錄結果）或使用者電腦上的路徑；畫面上"
        "的錯誤會被截圖附到公開的 GitHub Issues（ADR-0005）。回應改成使用者看得懂的固定訊息，"
        "原因用模組的 logger 寫進 log（資料庫例外用 describe_db_error(e)），例外用 "
        "raise … from e 接起來；要依例外挑訊息，用比較或 isinstance 判斷。例外類別寫明訊息就是"
        "給使用者看的，才把它加進這個測試的 USER_FACING_ERRORS；刻意要給使用者看例外原文的 "
        "except，加進 FORWARDING_HANDLERS。兩者都要寫明理由。")
    stale = sorted(set(FORWARDING_HANDLERS) - forwarding, key=str)
    assert not stale, (
        "FORWARDING_HANDLERS 裡的 except 找不到，或已經不轉述例外：\n"
        + "\n".join(f"  {site.path}  {site.function}()  except {site.caught}" for site in stale)
        + "\n已經不轉述例外的，從清單拿掉；搬了檔案、改了函式名稱或接的例外的，照新的寫。")


def test_user_facing_errors_are_created_only_where_their_messages_are_written():
    def created_elsewhere(path: Path, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        return name in USER_FACING_ERRORS and _rel(path) not in USER_FACING_ERRORS[name][0]

    strays = sorted(f"  {_rel(path)}:{node.lineno}  {ast.unparse(node)}"
                    for path in _backend_files() for node in ast.walk(_tree(path))
                    if created_elsewhere(path, node))
    assert not strays, (
        "訊息寫給使用者看的例外，在寫訊息的檔案以外建立了：\n" + "\n".join(strays) + "\n"
        "api 接到這些例外時，會把訊息原樣給使用者看（這個測試的 USER_FACING_ERRORS），所以訊息"
        "只能是寫訊息的那個檔案裡的固定句子。要報新的原因，在那個檔案加一句；要包住別的例外，"
        "改用別的例外類別，api 回應給固定訊息、原因寫進 log。")


def _endpoint_catching(except_block: str) -> ast.Module:
    return ast.parse("async def endpoint():\n    try:\n        await work()\n"
                     + textwrap.indent(textwrap.dedent(except_block), "    "))


@pytest.mark.parametrize("except_block", [
    pytest.param("""
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"存不進去：{e}") from e
        """, id="http-detail"),
    pytest.param("""
        except ValueError as e:
            return {"success": False, "message": str(e)}
        """, id="returned-content"),
    pytest.param("""
        except OSError as e:
            await websocket.send_json({"status_text": repr(e)})
        """, id="websocket-message"),
    pytest.param("""
        except Exception as e:
            _state.update(state="failed", error=str(e))
        """, id="state-returned-later"),
    pytest.param("""
        except Exception as e:
            message = describe_db_error(e)
            raise HTTPException(status_code=500, detail=message) from e
        """, id="log-description-in-response"),
    pytest.param("""
        except (UnsafeUploadFilenameError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        """, id="partly-user-facing"),
    pytest.param("""
        except Exception:
            raise HTTPException(status_code=500, detail=traceback.format_exc())
        """, id="traceback-text"),
])
def test_forwarding_check_catches_each_way_into_a_response(except_block):
    assert list(_forwarded_exceptions("backend/app/api/example.py",
                                      _endpoint_catching(except_block), {})), (
        "這段 except 把例外放進了回應，檢查卻沒抓到：改 _forwarding_statements，讓它認得這種寫法")


@pytest.mark.parametrize("except_block", [
    pytest.param("""
        except Exception as e:
            logger.error(f"存檔失敗: {describe_db_error(e)}", exc_info=True)
            raise HTTPException(status_code=500, detail="設定沒有存進資料庫") from e
        """, id="log-and-raise-from"),
    pytest.param("""
        except OSError as e:
            logger.error(f"存檔失敗: {e}")
            if e.errno == errno.ENOSPC:
                raise HTTPException(status_code=507, detail="磁碟空間不足") from e
            raise HTTPException(status_code=500, detail="檔案沒有存進去") from e
        """, id="pick-a-fixed-message"),
    pytest.param("""
        except Exception as e:
            if not isinstance(e, TimeoutError):
                raise e
            raise HTTPException(status_code=504, detail="等太久了，請再試一次") from e
        """, id="isinstance-and-re-raise"),
    pytest.param("""
        except UnsafeUploadFilenameError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        """, id="user-facing-error"),
    pytest.param("""
        except OSError:
            raise HTTPException(status_code=500, detail="檔案沒有存進去") from None
        """, id="not-bound"),
])
def test_forwarding_check_allows_what_never_reaches_a_response(except_block):
    assert not list(_forwarded_exceptions("backend/app/api/example.py",
                                          _endpoint_catching(except_block), {})), (
        "這段 except 沒有把例外放進回應，檢查卻擋下了：改 _forwarding_statements，別擋 log、"
        "raise … from 與只判斷真假的寫法")


@pytest.mark.parametrize("group, forwarded", [
    pytest.param("(UnsafeUploadFilenameError, paths.MissingUploadError)", False, id="all-user-facing"),
    pytest.param("(UnsafeUploadFilenameError, OSError)", True, id="partly-user-facing"),
])
def test_forwarding_check_looks_at_every_exception_in_a_shared_constant(group, forwarded):
    endpoint = _endpoint_catching("""
        except REFUSALS as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        """)
    groups = _exception_groups([ast.parse(f"REFUSALS = {group}")])

    assert bool(list(_forwarded_exceptions("backend/app/api/example.py", endpoint, groups))) is forwarded


DOCKER_ONLY_PACKAGES = frozenset({"celery", "redis", "psycopg2", "gevent"})

DOCKER_ONLY_MODULES = frozenset({
    "app.celery.celery",
    "app.celery.task",
    "app.celery.batch_task",
    "app.runtime.celery_redis",
})

ALLOWED_DOCKER_ONLY_IMPORT = ("app.runtime.run_mode", "select", "app.runtime.celery_redis")


def _is_forbidden_import(importer: str, function: str | None, name: str) -> bool:
    if name.partition(".")[0] in DOCKER_ONLY_PACKAGES:
        return True
    return name in DOCKER_ONLY_MODULES and (importer, function, name) != ALLOWED_DOCKER_ONLY_IMPORT


def test_standalone_mode_never_imports_docker_only_code():
    violations = []
    for path in _backend_files():
        importer = _module_name(path)
        if importer in DOCKER_ONLY_MODULES:
            continue
        for lineno, function, names in _imports(path):
            hits = [name for name in names if _is_forbidden_import(importer, function, name)]
            if hits:
                violations.append(f"  {_rel(path)}:{lineno}  {hits[0]}")
    assert not violations, (
        "免安裝模式也會載入的模組 import 了 Docker 模式專用的套件或模組：\n"
        + "\n".join(sorted(violations)) + "\n"
        f"免安裝版沒有安裝 {'、'.join(sorted(DOCKER_ONLY_PACKAGES))}，一 import 就失敗；"
        "CI 有裝這些套件，跑測試看不出來。派送、撤銷、狀態廣播與取消旗標都經執行模式的介面"
        "（backend/app/runtime/run_mode.py 的 RunMode，用 run_mode.get() 取得）；要加功能時加進 "
        "RunMode，CeleryRedisRunMode 用這些套件實作，InProcessRunMode 用行程內的替代實作。"
        "確定這個模組只在 Docker 模式載入時，才把它加進這個測試的 DOCKER_ONLY_MODULES。")


def _celery_tasks() -> dict[str, str]:
    def is_task_decorator(node: ast.expr) -> bool:
        target = node.func if isinstance(node, ast.Call) else node
        return isinstance(target, ast.Attribute) and target.attr == "task"

    return {
        node.name: _rel(path)
        for path in _backend_files()
        for node in ast.walk(_tree(path))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(is_task_decorator(decorator) for decorator in node.decorator_list)}


def _methods(path: Path, class_name: str) -> dict[str, ast.AST]:
    for node in _tree(path).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {item.name: item for item in node.body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    pytest.fail(f"{_rel(path)} 裡找不到 class {class_name}：搬家或改名的話，跟著改這個測試")


def _names_used(function: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.name.rpartition(".")[2])
    return names


def test_every_celery_task_can_be_dispatched_in_both_run_modes():
    tasks = _celery_tasks()
    assert tasks, ("找不到任何 @celery_app.task：任務的註冊方式改了的話，"
                   "跟著改這個測試的 _celery_tasks()")
    interface_methods = _methods(RUNTIME / "run_mode.py", "RunMode")
    celery_redis_methods = _methods(RUNTIME / "celery_redis.py", "CeleryRedisRunMode")
    in_process_methods = _methods(RUNTIME / "in_process.py", "InProcessRunMode")
    problems = []
    for task, where in sorted(tasks.items()):
        senders = sorted(name for name, method in celery_redis_methods.items()
                         if task in _names_used(method))
        if not senders:
            problems.append(f"  {task}（{where}）：CeleryRedisRunMode 沒有任何方法派送它")
        for name in senders:
            if name not in interface_methods:
                problems.append(f"  {task}：派送它的 CeleryRedisRunMode.{name} 不在 RunMode 介面裡")
            if name not in in_process_methods:
                problems.append(f"  {task}：InProcessRunMode 沒有 {name}，免安裝模式派送不了")
    assert not problems, (
        "Docker 模式的每個 Celery 任務，在免安裝模式都要有行程內的對應：\n"
        + "\n".join(problems) + "\n"
        "在執行模式的介面（backend/app/runtime/run_mode.py 的 RunMode）加一個 submit_… 方法："
        "CeleryRedisRunMode 用它派送這個 Celery 任務，InProcessRunMode 用執行緒池跑同一個任務本體。"
        "任務本體放 backend/app/tasks/，Celery 任務只轉呼叫它；API 一律經 run_mode.get() 派送。")


DB_CLOCK_FUNCTIONS = frozenset({"now", "current_timestamp", "localtimestamp"})


def _is_db_clock(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Attribute) and node.attr in DB_CLOCK_FUNCTIONS):
        return False
    owner = node.value
    return (isinstance(owner, ast.Name) and owner.id == "func"
            or isinstance(owner, ast.Attribute) and owner.attr == "func")


def test_timestamps_are_generated_in_python_not_by_the_database():
    violations = _matching_nodes(_backend_files(), _is_db_clock)
    assert not violations, (
        "時間戳要在 Python 端產生，不用資料庫的時間函式：\n" + "\n".join(violations) + "\n"
        "Postgres 容器與免安裝版的 SQLite 對 CURRENT_TIMESTAMP 的時區處理不同（SQLite 一律是 "
        "UTC），和 Python 端寫入、比較用的本地時間會差好幾個小時。欄位預設值用 "
        "default=datetime.now、onupdate=datetime.now（見 backend/app/database/models.py 的 "
        "ModelConfiguration.last_updated），查詢時也拿 datetime.now() 比較。")


# 模型與轉錄流程（backend/app/transcription/）用到的外部模組（#399）：設定與錯誤碼、例外、logger 與路徑之類的
# 共用工具，供應商介面與轉錄結果的資料型別，任務參數與提示詞，以及寫除錯產物的 inspection_artifacts
TRANSCRIPTION_OUTSIDE_IMPORTS = frozenset({
    "app.celery.models",
    "app.core.config",
    "app.core.default_prompt",
    "app.core.error_codes",
    "app.core.speaker_count",
    "app.exceptions",
    "app.provider.base",
    "app.provider.registry",
    "app.services.inspection_artifacts",
    "app.services.transcription.models",
    "app.utils.audio",
    "app.utils.binaries",
    "app.utils.commands",
    "app.utils.logger",
    "app.utils.paths",
})


def _backend_module(name: str) -> str | None:
    parts = name.split(".")
    while parts:
        path = BACKEND.joinpath(*parts)
        if path.with_suffix(".py").is_file() or (path / "__init__.py").is_file():
            return ".".join(parts)
        parts.pop()
    return None


def test_transcription_imports_only_the_listed_outside_modules():
    files = sorted(TRANSCRIPTION.rglob("*.py"))
    assert files, f"{_rel(TRANSCRIPTION)} 底下沒有程式：轉錄流程搬家的話，跟著改這個測試的 TRANSCRIPTION"
    outside = sorted({
        f"  {_rel(path)}:{line}  {module}"
        for path in files
        for line, _, names in _imports(path)
        for module in {_backend_module(name) for name in names if name.startswith("app.")}
        if module and not module.startswith("app.transcription")
        and module not in TRANSCRIPTION_OUTSIDE_IMPORTS
    })
    assert not outside, (
        "轉錄流程用到了清單以外的後端模組：\n" + "\n".join(outside) + "\n"
        "決定模型寫出什麼的程式（去靜音、切段、接續、說話者、模型本身）搬進 backend/app/transcription/，"
        "CI 才會在動到它的 PR 上標出要跑本機 GPU 驗證；共用的工具或資料型別加進 "
        "TRANSCRIPTION_OUTSIDE_IMPORTS，註解寫明它為什麼不影響模型寫出什麼。")

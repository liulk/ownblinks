import contextlib
import json
import logging
import logging.handlers
import os
import sqlite3

from typing import Annotated, Type, TypeVar, Any

import aiohttp
import pydantic

from fastapi import FastAPI, HTTPException, Response
from fastapi import Depends, Request, Body
from fastapi import status
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from blinkpy.blinkpy import Blink
from blinkpy.auth import Auth, BlinkTwoFARequiredError
from blinkpy.helpers.util import json_load

# Configure the root logger
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Fastapi pydantic accept both form data and json
# https://share.google/aimode/cj8MwNxv0eI4GGAky

T = TypeVar("T", bound=pydantic.BaseModel)

def parse_body_or_form(model: Type[T]):
  async def dependency(request: Request) -> T:
    content_type = request.headers.get("content-type", "")

    try:
      if content_type.startswith("application/json"):
        data = await request.json()
      elif (
          content_type.startswith("application/x-www-form-urlencoded") or
          content_type.startswith("multipart/form-data")
      ):
        form_data = await request.form()
        data = dict(form_data)
      else:
        raise HTTPException(
          status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
          detail="Unsupported Content-Type. Use JSON or Form Data.",
        )

      # Validate and coerce types (e.g., converting form string "25" to int 25)
      return model.model_validate(data)

    except ValidationError as exc:
      # Return standard FastAPI 422 validation error format
      raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=exc.errors(),
      )

  return dependency

EXCLUDED_HEADERS = {
  "content-encoding",
  "content-length",
  "transfer-encoding",
  "connection",
}

async def streaming_from_aiohttp_response(response: aiohttp.ClientResponse):
  headers = {
    k: v
    for k, v in response.headers.items()
    if k.lower() not in EXCLUDED_HEADERS
  }

  async def generator():
    async with response:
      response.raise_for_status()
      async for chunk in response.content.iter_any():
        yield chunk

  return StreamingResponse(
    generator(), status_code=response.status, headers=headers,
    media_type=response.headers.get("content-type"),
  )

cred_file: str | None = None
blink: Blink | None = None
session: aiohttp.ClientSession | None = None
db: sqlite3.Connection | None = None

class LoginRequest(pydantic.BaseModel):
  username: str
  password: str

class TwoFARequest(pydantic.BaseModel):
  code: str

def any_environ(*keys, default=None):
  for k in keys:
    if k in os.environ:
      return os.environ[k]
  return default

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
  global cred_file, blink, session, db
  state_dir = any_environ('STATE_DIRECTORY', 'RUNTIME_DIRECTORY', 'RUN_DIR')
  cred_file = os.path.join(state_dir or '.', 'blink_creds.json')
  session = aiohttp.ClientSession()
  blink = Blink(session=session)
  db = setup_sqlite3()

  # Load saved credentials if they exist
  if os.path.exists(cred_file):
    creds = await json_load(cred_file)
    blink.auth = Auth(creds, no_prompt=True)
    try:
      await blink.start()
    except BlinkTwoFARequiredError:
      logger.info("2FA required. Call POST /auth/2fa with your email PIN.")

  yield

  db.close()
  await session.close()

app = FastAPI(lifespan=lifespan)

# Blink handling

@app.post("/auth/login")
async def login(response: Response, data: Annotated[
    LoginRequest,
    Depends(parse_body_or_form(LoginRequest)),
]):
  """Initial login if no saved credential file exists."""
  blink.auth = Auth({"username": data.username, "password": data.password}, no_prompt=True)
  try:
    await blink.start()
    await blink.save(cred_file)
    response.headers["HX-Trigger"] = "auth"
    return {"status": "success"}
  except BlinkTwoFARequiredError as e:
    logger.exception("/auth/login")
    return {"status": "twofa", "message": "Submit the PIN sent to your email to /auth/2fa", "twofa": ""}
  except:
    logger.exception("/auth/login")
    raise

@app.post("/auth/2fa")
async def verify_2fa(response: Response, data: Annotated[
    TwoFARequest,
    Depends(parse_body_or_form(TwoFARequest)),
]):
  """Complete 2FA verification and persist session tokens."""
  if not await blink.send_2fa_code(data.code):
    raise HTTPException(status_code=400, detail="Invalid 2FA code")
  await blink.setup_post_verify()
  await blink.save(cred_file)
  response.headers["HX-Trigger"] = "auth"
  return {"status": "authenticated"}

def celsius(f):
  return int((f - 32) * 5 / 9)

@app.get("/cameras")
async def list_cameras():
  """Return available cameras and their statuses."""
  if not blink.available:
    return {}

  return [
    {
      "name": sync_name,
      "network_id": sync_module.network_id,
      "cameras": [
        {
          "name": camera_name,
          "id": cam.camera_id,
          "battery": cam.battery,
          "fahrenheit": cam.temperature,
          "celsius": celsius(cam.temperature),
          "motion_enabled": cam.motion_enabled,
          "motion_detected": cam.motion_detected,
        }
        for camera_name, cam in sync_module.cameras.items()
      ],
    }
    for sync_name, sync_module in blink.sync.items()
  ]

@app.get("/cameras/{camera_name}/thumbnail")
async def get_thumbnail(camera_name: str):
  """Get the camera thumbnail and return the JPEG image bytes."""
  camera = blink.cameras.get(camera_name)
  if not camera:
    raise HTTPException(status_code=404, detail="Camera not found")

  if camera.image_from_cache:
    return Response(content=camera.image_from_cache, media_type="image/jpeg")

  return await streaming_from_aiohttp_response(await camera.get_thumbnail())

@app.post("/cameras/{camera_name}/snapshot")
async def take_snapshot(camera_name: str):
  """Trigger a new snapshot and return the JPEG image bytes."""
  camera = blink.cameras.get(camera_name)
  if not camera:
    raise HTTPException(status_code=404, detail="Camera not found")

  await camera.snap_picture()
  await blink.refresh()

  if not camera.image_from_cache:
    raise HTTPException(status_code=500, detail="Failed to retrieve image")

  return Response(content=camera.image_from_cache, media_type="image/jpeg")

# OwnTracks locations handling

def setup_locations_logger():
  """Configures locations logging.

  This logger is used to log the locations reported by OwnTracks.  It
  is entirely optional and only serves development purpose.  Enabling
  comes with privacy risk.
  """
  log_dir = any_environ('LOGS_DIRECTORY', 'LOG_DIR')
  if not log_dir:
    logger = logging.getLogger('null')
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger

  if not os.path.isdir(log_dir):
    os.makedirs(log_dir)
  logger = logging.getLogger('locations')
  logger.setLevel(logging.INFO)

  handler = logging.handlers.RotatingFileHandler(
    filename=os.path.join(log_dir, 'locations.log'),
    maxBytes=1 << 20,
    backupCount=3,
    encoding='utf-8',
  )
  handler.setFormatter(logging.getLogger().handlers[0].formatter)

  logger.addHandler(handler)
  return logger

locations_logger = setup_locations_logger()

def setup_sqlite3():
  """Configure sqlite3 for tracking devices in region.

  Shared runtime state is optional but allows multiple uvicorn workers
  to track devices in region.  State persistence is also optional as
  devices will periodically report their regions.

  Otherwise, an in-memory database will be used, but this might cause
  inconsistent arming behavior with multiple workers.
  """
  state_dir = any_environ('STATE_DIRECTORY', 'RUNTIME_DIRECTORY', 'RUN_DIR')
  if not state_dir:
    db = sqlite3.connect(':memory:')
  else:
    db_dir = os.path.join(state_dir, 'db')
    if not os.path.isdir(db_dir):
      os.makedirs(db_dir)
    db_path = os.path.join(db_dir, 'locations.db')
    db = sqlite3.connect(db_path)

  with db, contextlib.closing(db.cursor()) as cursor:
    cursor.execute('PRAGMA journal_mode=WAL')
    cursor.execute('PRAGMA busy_timeout=5000')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS inregions (
      topic TEXT,
      region TEXT
    )
    ''')

  return db

def db_update_inregions(topic, regions):
  with db, contextlib.closing(db.cursor()) as cursor:
    cursor.execute('DELETE FROM inregions WHERE topic = ?', (topic,))
    cursor.executemany(
      'INSERT INTO inregions (topic, region) VALUES (?, ?)',
      [(topic, region) for region in regions])

def db_region_enter(topic, region):
  with db, contextlib.closing(db.cursor()) as cursor:
    cursor.execute(
      'INSERT INTO inregions (topic, region) VALUES (?, ?)', (topic, region))

def db_region_leave(topic, region):
  with db, contextlib.closing(db.cursor()) as cursor:
    cursor.execute(
      'DELETE FROM inregions WHERE topic = ? AND region = ?', (topic, region))

def db_num_inregion(region):
  with db, contextlib.closing(db.cursor()) as cursor:
    cursor.execute('SELECT COUNT(*) FROM inregions WHERE region = ?', (region,))
    return cursor.fetchone()[0]

@app.post("/locations")
async def locations(data: dict[str, Any] = Body(...)):
  locations_logger.info('%s', json.dumps(data))

  match data.get('_type'):
    case 'location':
      topic = data.get('topic', '')
      regions = data.get('inregions', [])
      db_update_inregions(topic, regions)
      return []

    case 'transition':
      topic = data.get('topic', '').removesuffix('/event')
      region = data.get('desc', '')

      # OwnTracks reports transtion events 'enter' and 'leave' before
      # reporting location inregions.
      match data.get('event', ''):
        case 'enter':
          db_region_enter(topic, region)
        case 'leave':
          db_region_leave(topic, region)

      num = db_num_inregion(region)
      logger.info('%d devices in region %s', num, region)

      if region not in blink.sync:
        logger.info('blink sync module not found for region: %s', region)
        return []

      action = 'arming' if not num else 'disarming'
      logger.info('%s sync module: %s', action, region)
      await blink.sync[region].async_arm(not num)
      await blink.refresh()
      return []

  return []

@app.get("/region/{name}")
async def region(name: str):
  result = {'num_inregion': db_num_inregion(name)}
  if name in blink.sync:
    await blink.refresh()
    if blink.sync[name].arm:
      result['armed'] = True
    else:
      result['disarmed'] = True
  else:
    result['unknown'] = True

  return result

# Static content handling

# 1. Define your API routes first
@app.get("/health")
async def health_check():
  if blink.available:
    return {"status": "authenticated", "message": "Authenticated"}
  else:
    return {"status": "unauthenticated", "message": "Need Login"}

# 2. Mount the static directory at the root path last
app.mount("/", StaticFiles(directory="static", html=True), name="static")

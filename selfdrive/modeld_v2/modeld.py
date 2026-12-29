#!/usr/bin/env python3
"""
modeld_v2 for the 2026 sunnypilot driving model format (single SPTGPLN1 "chunked" artifact,
catalog driving_models_v25 / json version 21), ported onto this 0.10.1-based tree.

Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
This file is part of sunnypilot and is licensed under the MIT License.
"""
import gc
import os
os.environ['GMMU'] = '0'
import time
import numpy as np
from setproctitle import setproctitle

import cereal.messaging as messaging
from cereal import car, log
from cereal.messaging import PubMaster, SubMaster
from msgq.visionipc import VisionIpcClient, VisionStreamType, VisionBuf
from opendbc.car.car_helpers import get_demo_car_params
from openpilot.common.swaglog import cloudlog
from openpilot.common.params import Params
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import config_realtime_process, DT_MDL
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.common.transformations.model import get_warp_matrix
from openpilot.system import sentry
from openpilot.system.hardware import TICI
os.environ['DEV'] = 'QCOM' if TICI else 'CPU'
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.epl_lane_offset import lane_offset_curvature, read_lane_offset_cm

from openpilot.selfdrive.modeld_v2.control_helpers import get_accel_from_plan, smooth_value, should_stop
from openpilot.selfdrive.modeld_v2.fill_model_msg import fill_model_msg, fill_pose_msg, PublishState, get_curvature_from_output
from openpilot.selfdrive.modeld_v2.parse_model_outputs import Parser
from openpilot.selfdrive.modeld_v2.constants import ModelConstants, Plan
from openpilot.selfdrive.modeld_v2.meta_helper import load_meta_constants
from openpilot.selfdrive.modeld_v2.helpers import load_model
from openpilot.selfdrive.modeld_v2.frame_fusion import fused_with_warp
from openpilot.selfdrive.modeld_v2.model_adapters import get_model_adapter
from openpilot.selfdrive.modeld_v2.livedelay import get_lat_delay
from openpilot.selfdrive.modeld_v2.model_bundle import get_active_bundle

PROCESS_NAME = "selfdrive.modeld.modeld_tinygrad"


def find_driving_pkl(bundle) -> str | None:
  if (override := os.environ.get('COMBINED_MODEL_PKL')) and os.path.exists(override):
    return override
  if bundle is None or not bundle.models:
    return None
  path = getattr(bundle, 'model_path', '')
  return path if path and os.path.exists(path) else None


class FrameMeta:
  frame_id: int = 0
  timestamp_sof: int = 0
  timestamp_eof: int = 0

  def __init__(self, vipc=None):
    if vipc is not None:
      self.frame_id, self.timestamp_sof, self.timestamp_eof = vipc.frame_id, vipc.timestamp_sof, vipc.timestamp_eof


class ModelState:
  def __init__(self, cam_w: int, cam_h: int, bundle=None, pkl_path: str | None = None):
    self.lat_delay = None
    try:
      cached_lat_delay = Params().get("LagdValueCache", return_default=True)
      if cached_lat_delay not in (None, ""):
        self.lat_delay = float(cached_lat_delay)
    except Exception:
      self.lat_delay = None
    if bundle is None and pkl_path is None:
      bundle = get_active_bundle()
    pkl_path = pkl_path or find_driving_pkl(bundle)
    assert pkl_path is not None, "active model bundle has no downloaded driving pkl"

    self.generation = int(bundle.generation) if bundle is not None else None
    overrides = {o.key: o.value for o in bundle.overrides} if bundle is not None else {}
    self.LAT_SMOOTH_SECONDS = float(overrides.get('lat', ".0"))
    self.LONG_SMOOTH_SECONDS = float(overrides.get('long', ".0"))
    self.MIN_LAT_CONTROL_SPEED = 0.3

    cloudlog.warning(f"loading combined pkl: {pkl_path}")
    jits = load_model(pkl_path, extend=fused_with_warp(cam_w, cam_h, False))
    metadata = jits['metadata']
    self.DEV = 'QCOM' if TICI else 'CPU'
    warp_dev = metadata.get('warp_dev', 'QCOM') if TICI else 'CPU'
    self.adapter = get_model_adapter(jits, cam_w, cam_h, self.DEV, self.DEV, warp_dev, False)
    a = self.adapter
    self.vision_output_slices = a.vision_output_slices
    self._policy_slices_list = a._policy_slices_list
    self._combined_model_type = a._combined_model_type
    self._policy_keys = a._policy_keys
    self._has_on_policy = a._has_on_policy
    self.numpy_inputs = a.numpy_inputs

    is_20hz = bundle.is20hz if bundle is not None else self._combined_model_type in ('split', 'multi_policy')
    if is_20hz:
      from openpilot.selfdrive.modeld_v2.split_model_constants import SplitModelConstants
      self.constants = SplitModelConstants()
    else:
      self.constants = ModelConstants()
    self.parser = Parser()
    self.prev_desire = np.zeros(self.constants.DESIRE_LEN, dtype=np.float32)

  @property
  def mlsim(self) -> bool:
    return bool(self.generation is not None and self.generation >= 11)

  @property
  def vision_input_names(self) -> list[str]:
    return self.adapter._vision_input_names

  @property
  def desire_key(self) -> str:
    return self.adapter._desire_key

  def warmup(self) -> None:
    frames, transforms, inputs = self.adapter.get_dummy_inputs()
    self.run(frames, transforms, inputs)
    self.adapter.reset_warmup_buffers()
    self.prev_desire[:] = 0

  def _inp(self, key):
    return self.numpy_inputs[key].flat if self.adapter.is_native else self.numpy_inputs[key]

  def run(self, bufs: dict[str, VisionBuf], transforms: dict[str, np.ndarray], inputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    self.adapter.copy_frames(bufs)

    dk = self.desire_key
    inputs[dk][0] = 0
    self._inp(dk)[:] = np.where(inputs[dk] - self.prev_desire > .99, inputs[dk], 0)
    self.prev_desire[:] = inputs[dk]
    for key in ('traffic_convention', 'lateral_control_params', 'action_t'):
      if key in self.numpy_inputs and key in inputs:
        self.numpy_inputs[key][:] = inputs[key]

    if self.adapter.is_native:
      for i, key in enumerate(self.vision_input_names):
        if key in transforms:
          self.numpy_inputs['tfm'][i] = transforms[key].reshape(3, 3)
    else:
      self.numpy_inputs['tfm'][:, :] = transforms[self.adapter._road_key].reshape(3, 3)
      self.numpy_inputs['big_tfm'][:, :] = transforms[self.adapter._wide_key].reshape(3, 3)

    raw = self.adapter.run()

    if self._combined_model_type == 'supercombo':
      out = raw.numpy().flatten()
      outputs = self.parser.parse_outputs({k: out[np.newaxis, v] for k, v in self.vision_output_slices.items()})
      if 'prev_feat' in self.numpy_inputs and 'hidden_state' in self.vision_output_slices:
        self._inp('prev_feat')[:] = out[self.vision_output_slices['hidden_state']]
    else:
      vout = raw[0].numpy().flatten()
      outputs = self.parser.parse_vision_outputs({k: vout[np.newaxis, v] for k, v in self.vision_output_slices.items()})
      if 'prev_feat' in self.numpy_inputs and 'hidden_state' in self.vision_output_slices:
        self._inp('prev_feat')[:] = vout[self.vision_output_slices['hidden_state']]
      for i, slices in enumerate(self._policy_slices_list):
        pout = raw[i + 1].numpy().flatten()
        parsed = self.parser.parse_policy_outputs({k: pout[np.newaxis, v] for k, v in slices.items()})
        if 'off' in self._policy_keys[i] and self._has_on_policy:
          # the on-policy head owns the plan/action; off-policy only contributes perception outputs
          for key in ('plan', 'planplus', 'action'):
            if any(key in self._policy_slices_list[j] for j, k in enumerate(self._policy_keys) if 'on' in k.lower()):
              parsed.pop(key, None)
        outputs.update(parsed)
      if 'planplus' in outputs and 'plan' in outputs:
        outputs['plan'] = outputs['plan'] + outputs['planplus']

    if 'desired_curvature' in outputs and 'prev_desired_curv' in self.numpy_inputs:
      buf = self.numpy_inputs['prev_desired_curv']
      buf[0, :-1] = buf[0, 1:]
      buf[0, -1, :] = outputs['desired_curvature'][0, :] if not self.mlsim else 0
    return outputs

  def get_action_from_model(self, model_output: dict[str, np.ndarray], prev_action: log.ModelDataV2.Action,
                            lat_action_t: float, long_action_t: float, v_ego: float,
                            lane_offset_cm: float = 0.0) -> log.ModelDataV2.Action:
    if 'action' not in model_output:
      plan = model_output['plan'][0]
      desired_accel = get_accel_from_plan(plan[:, Plan.VELOCITY][:, 0], plan[:, Plan.ACCELERATION][:, 0], self.constants.T_IDXS,
                                          action_t=long_action_t)
      desired_curvature = get_curvature_from_output(model_output, plan, v_ego, lat_action_t, self.mlsim)
    else:
      # deep-RL models (2026) emit the action directly: [lateral accel, longitudinal accel]
      desired_accel = float(model_output['action'][0, 1])
      desired_curvature = float(model_output['action'][0, 0]) / (max(1.0, v_ego)) ** 2

    if lane_offset_cm:
      desired_curvature += lane_offset_curvature(lane_offset_cm, v_ego)  # EPL lane offset

    stop = should_stop(v_ego, desired_accel)
    desired_accel = smooth_value(desired_accel, prev_action.desiredAcceleration, self.LONG_SMOOTH_SECONDS)
    if self.generation is not None and self.generation >= 10:  # smooth curvature for post FOF models
      if v_ego > self.MIN_LAT_CONTROL_SPEED:
        desired_curvature = smooth_value(desired_curvature, prev_action.desiredCurvature, self.LAT_SMOOTH_SECONDS)
      else:
        desired_curvature = prev_action.desiredCurvature
    return log.ModelDataV2.Action(desiredCurvature=float(desired_curvature), desiredAcceleration=float(desired_accel), shouldStop=bool(stop))


def main(demo=False):
  cloudlog.warning("modeld init")
  sentry.set_tag("daemon", PROCESS_NAME)
  cloudlog.bind(daemon=PROCESS_NAME)
  setproctitle(PROCESS_NAME)
  gc.disable()

  while True:
    available_streams = VisionIpcClient.available_streams("camerad", block=False)
    if available_streams:
      use_extra_client = VisionStreamType.VISION_STREAM_WIDE_ROAD in available_streams and VisionStreamType.VISION_STREAM_ROAD in available_streams
      main_wide_camera = VisionStreamType.VISION_STREAM_ROAD not in available_streams
      break
    time.sleep(.1)

  vipc_client_main_stream = VisionStreamType.VISION_STREAM_WIDE_ROAD if main_wide_camera else VisionStreamType.VISION_STREAM_ROAD
  vipc_client_main = VisionIpcClient("camerad", vipc_client_main_stream, True)
  vipc_client_extra = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_WIDE_ROAD, False)
  cloudlog.warning(f"vision stream set up, main_wide_camera: {main_wide_camera}, use_extra_client: {use_extra_client}")
  while not vipc_client_main.connect(False):
    time.sleep(0.1)
  while use_extra_client and not vipc_client_extra.connect(False):
    time.sleep(0.1)
  cloudlog.warning(f"connected main cam with buffer size: {vipc_client_main.buffer_len} ({vipc_client_main.width} x {vipc_client_main.height})")

  st = time.monotonic()
  model = ModelState(cam_w=vipc_client_main.width, cam_h=vipc_client_main.height)
  model.warmup()
  cloudlog.warning(f"models loaded in {time.monotonic() - st:.1f}s, modeld starting")
  config_realtime_process(7, 54)

  pm = PubMaster(["modelV2", "drivingModelData", "cameraOdometry"])
  sm = SubMaster(["deviceState", "carState", "roadCameraState", "liveCalibration", "driverMonitoringState",
                  "carControl", "controlsState", "liveDelay"])
  publish_state = PublishState()
  params = Params()

  frame_dropped_filter = FirstOrderFilter(0., 10., 1. / model.constants.MODEL_FREQ)
  frame_id = 0
  last_vipc_frame_id = 0
  run_count = 0
  model_transform_main = np.zeros((3, 3), dtype=np.float32)
  model_transform_extra = np.zeros((3, 3), dtype=np.float32)
  live_calib_seen = False
  buf_main, buf_extra = None, None
  meta_main = FrameMeta()
  meta_extra = FrameMeta()

  if demo:
    CP = get_demo_car_params()
  else:
    CP = messaging.log_from_bytes(params.get("CarParams", block=True), car.CarParams)
  cloudlog.info("modeld got CarParams: %s", CP.brand)

  long_delay = CP.longitudinalActuatorDelay + model.LONG_SMOOTH_SECONDS
  prev_action = log.ModelDataV2.Action()
  DH = DesireHelper()
  meta_constants = load_meta_constants()
  epl_lane_offset_cm = 0.0  # EPL lane offset
  epl_lane_offset_tick = 0

  while True:
    while meta_main.timestamp_sof < meta_extra.timestamp_sof + 25000000:
      buf_main = vipc_client_main.recv()
      meta_main = FrameMeta(vipc_client_main)
      if buf_main is None:
        break
    if buf_main is None:
      cloudlog.debug("vipc_client_main no frame")
      continue

    if use_extra_client:
      while True:
        buf_extra = vipc_client_extra.recv()
        meta_extra = FrameMeta(vipc_client_extra)
        if buf_extra is None or meta_main.timestamp_sof < meta_extra.timestamp_sof + 25000000:
          break
      if buf_extra is None:
        cloudlog.debug("vipc_client_extra no frame")
        continue
      if abs(meta_main.timestamp_sof - meta_extra.timestamp_sof) > 10000000:
        cloudlog.error(f"frames out of sync! main: {meta_main.frame_id} ({meta_main.timestamp_sof / 1e9:.5f}),\
                       extra: {meta_extra.frame_id} ({meta_extra.timestamp_sof / 1e9:.5f})")
    else:
      buf_extra = buf_main
      meta_extra = meta_main

    sm.update(0)
    desire = DH.desire
    is_rhd = sm["driverMonitoringState"].isRHD
    frame_id = sm["roadCameraState"].frameId
    v_ego = max(sm["carState"].vEgo, 0.)
    if model.lat_delay is None or sm.frame % 60 == 0:
      model.lat_delay = get_lat_delay(params, sm["liveDelay"].lateralDelay)
    lat_delay = model.lat_delay + model.LAT_SMOOTH_SECONDS
    if sm.updated["liveCalibration"] and sm.seen['roadCameraState'] and sm.seen['deviceState']:
      device_from_calib_euler = np.array(sm["liveCalibration"].rpyCalib, dtype=np.float32)
      dc = DEVICE_CAMERAS[(str(sm['deviceState'].deviceType), str(sm['roadCameraState'].sensor))]
      model_transform_main = get_warp_matrix(device_from_calib_euler, dc.ecam.intrinsics if main_wide_camera else dc.fcam.intrinsics,
                                             False).astype(np.float32)
      model_transform_extra = get_warp_matrix(device_from_calib_euler, dc.ecam.intrinsics, True).astype(np.float32)
      live_calib_seen = True

    traffic_convention = np.zeros(2)
    traffic_convention[int(is_rhd)] = 1
    vec_desire = np.zeros(model.constants.DESIRE_LEN, dtype=np.float32)
    if 0 <= desire < model.constants.DESIRE_LEN:
      vec_desire[desire] = 1

    vipc_dropped_frames = max(0, meta_main.frame_id - last_vipc_frame_id - 1)
    frames_dropped = frame_dropped_filter.update(min(vipc_dropped_frames, 10))
    if run_count < 10:
      frame_dropped_filter.x = 0.
      frames_dropped = 0.
    run_count += 1
    frame_drop_ratio = frames_dropped / (1 + frames_dropped)

    bufs = {name: buf_extra if 'big' in name else buf_main for name in model.vision_input_names}
    transforms = {name: model_transform_extra if 'big' in name else model_transform_main for name in model.vision_input_names}

    frame_delay = DT_MDL       # frame capture -> now is ~50ms on average
    action_delay = DT_MDL / 2  # middle of the interval to the next model output
    lat_action_t = lat_delay + frame_delay + action_delay
    long_action_t = long_delay + frame_delay + action_delay

    inputs: dict[str, np.ndarray] = {model.desire_key: vec_desire, 'traffic_convention': traffic_convention}
    if 'lateral_control_params' in model.numpy_inputs:
      inputs['lateral_control_params'] = np.array([v_ego, lat_delay], dtype=np.float32)
    if 'action_t' in model.numpy_inputs:
      inputs['action_t'] = np.array([lat_action_t, long_action_t], dtype=np.float32)

    mt1 = time.perf_counter()
    model_output = model.run(bufs, transforms, inputs)
    model_execution_time = time.perf_counter() - mt1

    modelv2_send = messaging.new_message('modelV2')
    drivingdata_send = messaging.new_message('drivingModelData')
    posenet_send = messaging.new_message('cameraOdometry')

    if not sm['carControl'].latActive:
      prev_action.desiredCurvature = sm['controlsState'].curvature
    epl_lane_offset_tick += 1
    if epl_lane_offset_tick % 20 == 1:
      epl_lane_offset_cm = float(read_lane_offset_cm(params))
    action = model.get_action_from_model(model_output, prev_action, lat_action_t, long_action_t, v_ego, epl_lane_offset_cm)
    prev_action = action
    fill_model_msg(drivingdata_send, modelv2_send, model_output, action,
                   publish_state, meta_main.frame_id, meta_extra.frame_id, frame_id,
                   frame_drop_ratio, meta_main.timestamp_eof, model_execution_time, live_calib_seen, meta_constants)

    desire_state = modelv2_send.modelV2.meta.desireState
    lane_change_prob = desire_state[log.Desire.laneChangeLeft] + desire_state[log.Desire.laneChangeRight]
    _epl_edges = [(e.x, e.y) for e in modelv2_send.modelV2.roadEdges]
    DH.update(sm['carState'], sm['carControl'].latActive, lane_change_prob, _epl_edges)
    modelv2_send.modelV2.meta.laneChangeState = DH.lane_change_state
    modelv2_send.modelV2.meta.laneChangeDirection = DH.lane_change_direction
    drivingdata_send.drivingModelData.meta.laneChangeState = DH.lane_change_state
    drivingdata_send.drivingModelData.meta.laneChangeDirection = DH.lane_change_direction

    fill_pose_msg(posenet_send, model_output, meta_main.frame_id, vipc_dropped_frames, meta_main.timestamp_eof, live_calib_seen)
    pm.send('modelV2', modelv2_send)
    pm.send('drivingModelData', drivingdata_send)
    pm.send('cameraOdometry', posenet_send)
    last_vipc_frame_id = meta_main.frame_id


if __name__ == "__main__":
  try:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--demo', action='store_true', help='A boolean for demo mode.')
    args = parser.parse_args()
    main(demo=args.demo)
  except KeyboardInterrupt:
    cloudlog.warning(f"child {PROCESS_NAME} got SIGINT")
  except Exception:
    sentry.capture_exception()
    cloudlog.exception("modeld_v2 exception")
    raise

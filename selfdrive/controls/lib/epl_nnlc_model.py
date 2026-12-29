"""NNLC 网络前向推理（从 sunnypilot nnlc/model.py 移植，去掉 openpilot 依赖）。

模型 JSON 先经过 `epl_nnlc.validate_model_dict` 严格校验；输入/输出顺序与
sunnypilot 2025.002 的 18 输入 NNLC 模型保持一致。
"""

from __future__ import annotations

import os

import numpy as np

try:
  from .epl_nnlc import load_model_file
except ImportError:  # 平铺进 selfdrive/controls/lib 后的导入方式
  from epl_nnlc import load_model_file

ACTIVATION_FUNCTION_NAMES = {"σ": "sigmoid"}


def safe_exp(x):
  return np.exp(np.clip(x, -60.0, 60.0))


class NNTorqueModel:
  def __init__(self, params_file, zero_bias=False):
    if not params_file or not os.path.isfile(params_file):
      raise FileNotFoundError(f"no NN lateral weights: {params_file!r}")
    params = load_model_file(params_file)

    self.input_size = int(params["input_size"])
    self.output_size = int(params["output_size"])
    self.input_mean = np.array(params["input_mean"], dtype=np.float32).T
    self.input_std = np.array(params["input_std"], dtype=np.float32).T
    self.layers = []
    self.friction_override = False

    for layer_params in params["layers"]:
      w_key = next(k for k in layer_params.keys() if str(k).endswith("_W"))
      b_key = next(k for k in layer_params.keys() if str(k).endswith("_b"))
      W = np.array(layer_params[w_key], dtype=np.float32).T
      b = np.array(layer_params[b_key], dtype=np.float32).T
      if zero_bias:
        b = np.zeros_like(b)
      activation = str(layer_params["activation"])
      for k, v in ACTIVATION_FUNCTION_NAMES.items():
        activation = activation.replace(k, v)
      if activation not in ("sigmoid", "identity"):
        raise ValueError(f"Unknown activation: {activation}")
      self.layers.append((W, b, activation))
    self.friction_override = self._detect_friction_override()

  @staticmethod
  def sigmoid(x):
    return 1.0 / (1.0 + safe_exp(-x))

  @staticmethod
  def identity(x):
    return x

  def forward(self, x):
    for W, b, activation in self.layers:
      x = getattr(self, activation)(x.dot(W) + b)
    return x

  def evaluate(self, input_array):
    in_len = len(input_array)
    if in_len != self.input_size:
      if 2 <= in_len < self.input_size:
        input_array = list(input_array) + [0.0] * (self.input_size - in_len)
      else:
        raise ValueError(f"Input array length {in_len} must be length 2 or greater and <= {self.input_size}")

    input_array = np.array(input_array, dtype=np.float32)
    input_array = (input_array - self.input_mean) / self.input_std
    output_array = self.forward(input_array)
    return float(output_array[0, 0])

  def _detect_friction_override(self):
    y = self.evaluate([10.0, 0.0, 0.2])
    return bool(y < 0.1)

"""Turns a microWakeWord streaming .tflite into Rust for src/wake/model.rs (run in the image).

    python3 training/export_model.py MODEL.tflite MANIFEST.json OUT_DIR NAME

Writes OUT_DIR/NAME.rs (`pub static MODEL: Model`, expecting `WEIGHTS: &[u8]` in scope) and
OUT_DIR/NAME.bin (filters, biases and lookup tables, 4-byte aligned).

The graph is fixed, so everything TFLite-Micro would work out at Prepare time is worked out
here: resource variables become arena regions with initial values; RESHAPE, CONCATENATION,
STRIDED_SLICE, SPLIT_V, READ_VARIABLE and ASSIGN_VARIABLE become block copies; LOGISTIC and
QUANTIZE become 256-entry tables computed by TFLM's own kernels (training/lut.cc); conv and
fully-connected requantisation constants are computed with TFLM's QuantizeMultiplier.
Anything outside what microWakeWord models use fails loudly.
"""

import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import tflite
from tflite.BuiltinOperator import BuiltinOperator as B
from tflite.TensorType import TensorType as T

OPS = {v: k for k, v in B.__dict__.items() if not k.startswith("_")}
LUT_BIN = "/tmp/odysseus_lut"
TFLM = "/opt/tflm/tensorflow/lite/micro/kernels/internal"
ACT_NONE, ACT_RELU = 0, 1


def fail(msg):
    sys.exit(f"export_model: {msg}")


def quantize_multiplier(m: float):
    """TFLM QuantizeMultiplier (double rounding build): (multiplier, shift)."""
    if m == 0.0:
        return 0, 0
    q, shift = math.frexp(m)
    q_fixed = int(math.copysign(math.floor(abs(q * (1 << 31)) + 0.5), q))  # TfLiteRound
    assert q_fixed <= 1 << 31
    if q_fixed == 1 << 31:
        q_fixed //= 2
        shift += 1
    if shift < -31:
        shift, q_fixed = 0, 0
    return q_fixed, shift


def lut(*args) -> bytes:
    if not Path(LUT_BIN).exists():
        subprocess.run(["g++", "-O1", "-I/opt/tflm", "-o", LUT_BIN, "training/lut.cc",
                        f"{TFLM}/quantization_util.cc", f"{TFLM}/common.cc"], check=True)
    out = subprocess.run([LUT_BIN, *map(str, args)], check=True, capture_output=True, text=True).stdout
    vals = [int(v) for v in out.split()]
    assert len(vals) == 256
    return bytes(v & 0xFF for v in vals)


def f32(x) -> str:
    """A float32 as a Rust literal that round-trips."""
    return repr(float(np.float32(x))) + "f32"


class Graph:
    def __init__(self, path):
        self.buf = open(path, "rb").read()
        self.m = tflite.Model.GetRootAsModel(self.buf, 0)
        self.codes = [max(self.m.OperatorCodes(i).BuiltinCode(), self.m.OperatorCodes(i).DeprecatedBuiltinCode())
                      for i in range(self.m.OperatorCodesLength())]

    def ops(self, g):
        for i in range(g.OperatorsLength()):
            o = g.Operators(i)
            yield OPS[self.codes[o.OpcodeIndex()]], o

    def data(self, t):
        b = self.m.Buffers(t.Buffer())
        if b is None or b.DataLength() == 0:
            return None
        return b.DataAsNumpy().tobytes()

    @staticmethod
    def options(o, cls):
        tab = o.BuiltinOptions()
        opt = cls()
        opt.Init(tab.Bytes, tab.Pos)
        return opt


def var_name(g, o, gr):
    return gr.options(o, tflite.VarHandleOptions).SharedName()


def export(model_path, manifest_path, out_dir, name):
    gr = Graph(model_path)
    if gr.m.SubgraphsLength() != 2:
        fail("expected a main and an init subgraph")
    main, init = gr.m.Subgraphs(0), gr.m.Subgraphs(1)
    tensor = main.Tensors
    shape = lambda t: [int(d) for d in tensor(t).ShapeAsNumpy()] if tensor(t).ShapeLength() else []
    size = lambda t: int(np.prod(shape(t))) if shape(t) else 1

    def quant(t):
        q = tensor(t).Quantization()
        return [float(s) for s in q.ScaleAsNumpy()], [int(z) for z in q.ZeroPointAsNumpy()]

    # resource variables: initial values from the init subgraph
    init_val = {}
    handles = {}
    for op, o in gr.ops(init):
        if op == "VAR_HANDLE":
            handles[o.Outputs(0)] = var_name(init, o, gr)
        elif op == "ASSIGN_VARIABLE":
            init_val[handles[o.Inputs(0)]] = gr.data(init.Tensors(o.Inputs(1)))
        else:
            fail(f"unexpected {op} in init subgraph")

    weights = bytearray()

    def put(b: bytes) -> int:
        while len(weights) % 4:
            weights.append(0)
        off = len(weights)
        weights.extend(b)
        return off

    # arena: variables first, then every activation tensor (ponytail: no liveness reuse)
    arena, var_off, var_init = 0, {}, []
    for v, val in init_val.items():
        var_off[v] = arena
        var_init.append((put(val), arena, len(val)))
        arena += len(val)
    t_off = {}
    for t in range(main.TensorsLength()):
        tt = tensor(t)
        if tt.Type() in (T.INT8, T.UINT8) and gr.data(tt) is None:
            t_off[t] = arena
            arena += size(t)

    res_var = {}  # resource tensor -> var name
    out_ops = []

    def copies(src_idx: np.ndarray, dst_off: int):
        src = src_idx.reshape(-1)
        runs, start = [], 0
        for i in range(1, len(src) + 1):
            if i == len(src) or src[i] != src[i - 1] + 1:
                runs.append((int(src[start]), dst_off + start, i - start))
                start = i
        out_ops.append(("copy", runs))

    def idx(t):
        return t_off[t] + np.arange(size(t)).reshape(shape(t))

    def const(t):
        return np.frombuffer(gr.data(tensor(t)), dtype=np.int32)

    def act_range(act, out_t):
        _, (zp,) = quant(out_t)
        if act == ACT_NONE:
            return -128, 127
        if act == ACT_RELU:
            return max(-128, zp), 127
        fail(f"activation {act}")

    def conv(o, depthwise):
        i, f, b, out = o.Inputs(0), o.Inputs(1), o.Inputs(2) if o.InputsLength() > 2 else -1, o.Outputs(0)
        opt = gr.options(o, tflite.DepthwiseConv2DOptions if depthwise else tflite.Conv2DOptions)
        if opt.DilationHFactor() != 1 or opt.DilationWFactor() != 1:
            fail("dilation")
        (_, ih, iw, ic), fs, (_, oh, ow, oc) = shape(i), shape(f), shape(out)
        fh, fw = fs[1], fs[2]
        sh, sw = opt.StrideH(), opt.StrideW()
        if opt.Padding() == 0:  # SAME, as TFLM ComputePaddingHeightWidth
            ph = max(((oh - 1) * sh + fh - ih) // 2, 0)
            pw = max(((ow - 1) * sw + fw - iw) // 2, 0)
        else:
            ph = pw = 0
        (in_s,), (in_zp,) = quant(i)
        (out_s,), (out_zp,) = quant(out)
        f_s, f_zp = quant(f)
        if any(f_zp):
            fail("filter zero point")
        f_s = f_s if len(f_s) > 1 else f_s * oc
        mults = [quantize_multiplier(float(np.float64(np.float32(in_s))) * float(np.float32(s)) / float(np.float32(out_s)))
                 for s in f_s]
        lo, hi = act_range(opt.FusedActivationFunction(), out)
        return dict(
            input=t_off[i], in_shape=(ih, iw, ic), filter=put(gr.data(tensor(f))), f_shape=tuple(fs),
            bias=put(gr.data(tensor(b))) if b >= 0 else 0xFFFFFFFF, output=t_off[out], out_shape=(oh, ow, oc),
            stride=(sh, sw), pad=(ph, pw), depthwise=str(depthwise).lower(),
            depth_multiplier=max(opt.DepthMultiplier(), 1) if depthwise else 1,
            in_zp=in_zp, out_zp=out_zp, act=(lo, hi), mult=[m for m, _ in mults], shift=[s for _, s in mults])

    for op, o in gr.ops(main):
        ins = [o.Inputs(k) for k in range(o.InputsLength())]
        outs = [o.Outputs(k) for k in range(o.OutputsLength())]
        if op in ("CALL_ONCE",):
            continue
        if op == "VAR_HANDLE":
            res_var[outs[0]] = var_name(main, o, gr)
        elif op == "READ_VARIABLE":
            v = res_var[ins[0]]
            copies(var_off[v] + np.arange(len(init_val[v])), t_off[outs[0]])
        elif op == "ASSIGN_VARIABLE":
            v = res_var[ins[0]]
            assert size(ins[1]) == len(init_val[v])
            copies(idx(ins[1]), var_off[v])
        elif op == "RESHAPE":
            copies(idx(ins[0]), t_off[outs[0]])
        elif op == "CONCATENATION":
            opt = gr.options(o, tflite.ConcatenationOptions)
            if opt.FusedActivationFunction() != ACT_NONE or len({tuple(map(tuple, quant(t))) for t in ins + outs}) != 1:
                fail("concatenation with activation or mixed quantisation")
            copies(np.concatenate([idx(t) for t in ins], axis=opt.Axis()), t_off[outs[0]])
        elif op == "STRIDED_SLICE":
            opt = gr.options(o, tflite.StridedSliceOptions)
            if opt.EllipsisMask() or opt.NewAxisMask() or opt.ShrinkAxisMask() or getattr(opt, "Offset", lambda: False)():
                fail("strided slice masks")
            begin, end, strides = const(ins[1]), const(ins[2]), const(ins[3])
            sl = tuple(slice(None if opt.BeginMask() >> d & 1 else int(begin[d]),
                             None if opt.EndMask() >> d & 1 else int(end[d]), int(strides[d]))
                       for d in range(len(begin)))
            got = idx(ins[0])[sl]
            assert list(got.shape) == shape(outs[0]), (got.shape, shape(outs[0]))
            copies(got, t_off[outs[0]])
        elif op == "SPLIT_V":
            sizes, axis = const(ins[1]), int(const(ins[2])[0])
            parts = np.split(idx(ins[0]), np.cumsum(sizes)[:-1], axis=axis)
            for p, t in zip(parts, outs):
                copies(p, t_off[t])
        elif op in ("CONV_2D", "DEPTHWISE_CONV_2D"):
            out_ops.append(("conv", conv(o, op == "DEPTHWISE_CONV_2D")))
        elif op == "FULLY_CONNECTED":
            opt = gr.options(o, tflite.FullyConnectedOptions)
            if opt.WeightsFormat() != 0:
                fail("fc weights format")
            i, f, b, out = ins[0], ins[1], ins[2] if len(ins) > 2 else -1, outs[0]
            (in_s,), (in_zp,) = quant(i)
            (out_s,), (out_zp,) = quant(out)
            f_s, f_zp = quant(f)
            if len(f_s) != 1 or f_zp[0] != 0:
                fail("per-channel or offset fc filter")
            m = quantize_multiplier(float(np.float32(in_s)) * float(np.float32(f_s[0])) / float(np.float32(out_s)))
            out_depth, in_depth = shape(f)
            if size(i) != in_depth or size(out) != out_depth:
                fail("fc with batches")
            lo, hi = act_range(opt.FusedActivationFunction(), out)
            out_ops.append(("fc", dict(
                input=t_off[i], in_depth=in_depth, filter=put(gr.data(tensor(f))),
                bias=put(gr.data(tensor(b))) if b >= 0 else 0xFFFFFFFF, output=t_off[out], out_depth=out_depth,
                in_zp=in_zp, out_zp=out_zp, act=(lo, hi), mult=m[0], shift=m[1])))
        elif op in ("LOGISTIC", "QUANTIZE"):
            i, out = ins[0], outs[0]
            (in_s,), (in_zp,) = quant(i)
            if tensor(i).Type() != T.INT8:
                fail(f"{op} input type")
            if op == "LOGISTIC":
                table = lut("logistic", f32(in_s)[:-3], in_zp)
            else:
                (out_s,), (out_zp,) = quant(out)
                kind = {T.INT8: "int8", T.UINT8: "uint8"}[tensor(out).Type()]
                table = lut("requant", f32(in_s)[:-3], in_zp, f32(out_s)[:-3], out_zp, kind)
            out_ops.append(("lut", dict(from_=t_off[i], to=t_off[out], len=size(i), table=put(table))))
        else:
            fail(f"op {op} not supported")

    (inp,), (outp,) = list(main.InputsAsNumpy()), list(main.OutputsAsNumpy())
    if tensor(inp).Type() != T.INT8 or tensor(outp).Type() != T.UINT8 or size(outp) != 1:
        fail("expected int8 input, one uint8 output")
    (in_s,), (in_zp,) = quant(inp)
    man = json.load(open(manifest_path))["micro"]
    frames = shape(inp)[1]

    def rs(op, a):
        if op == "copy":
            return "Op::Copy(&[" + ", ".join(f"[{s}, {d}, {n}]" for s, d, n in a) + "])"
        if op == "lut":
            return f"Op::Lut {{ from: {a['from_']}, to: {a['to']}, len: {a['len']}, table: {a['table']} }}"
        if op == "fc":
            return ("Op::Fc(Fc { " + ", ".join(f"{k}: {v}" for k, v in a.items() if k != "act")
                    + f", act: [{a['act'][0]}, {a['act'][1]}] }})")
        fields = []
        for k, v in a.items():
            if k in ("mult", "shift"):
                fields.append(f"{k}: &[{', '.join(map(str, v))}]")
            elif isinstance(v, tuple):
                fields.append(f"{k}: [{', '.join(map(str, v))}]")
            else:
                fields.append(f"{k}: {v}")
        return "Op::Conv(Conv { " + ", ".join(fields) + " })"

    counts = {}
    for op, _ in gr.ops(main):
        counts[op] = counts.get(op, 0) + 1
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.bin").write_bytes(bytes(weights))
    lines = [
        f"// @generated by training/export_model.py from {Path(model_path).name}; do not edit.",
        f"// ops: {counts}",
        f"pub const ARENA: usize = {arena};",
        f"pub const WAKE_WORD: &str = {json.dumps(json.load(open(manifest_path))['wake_word'])};",
        "pub static MODEL: Model = Model {",
        "    ops: &[",
        *[f"        {rs(op, a)}," for op, a in out_ops],
        "    ],",
        "    var_init: &[" + ", ".join(f"[{w}, {a}, {n}]" for w, a, n in var_init) + "],",
        f"    arena: {arena},",
        f"    input: {t_off[inp]},",
        f"    input_frames: {frames},",
        f"    input_scale: {f32(in_s)},",
        f"    input_zero_point: {in_zp},",
        f"    output: {t_off[outp]},",
        f"    cutoff: {f32(man['probability_cutoff'])},",
        f"    window: {man['sliding_window_size']},",
        "    weights: WEIGHTS,",
        "};",
    ]
    (out / f"{name}.rs").write_text("\n".join(lines) + "\n")
    print(f"{name}: {counts}")
    print(f"{name}: arena {arena} B, weights {len(weights)} B, {len(out_ops)} ops")


if __name__ == "__main__":
    export(*sys.argv[1:5])

# THEA's local assistant: models, quantization and pruning

THEA's assistant runs entirely inside the home. Nothing is sent to a cloud AI.

## How it works

```
"hall AC off"  ──► 1. plain parser (thea/agent.py) ──► control_device ──► MQTT ──► node ──► AC
"I'm boiling"  ──► 2. local model picks a tool  ─────┘      ▲
                                                            └ safety rules decide, not the model
```

1. **Parser first.** Everyday commands ("hall AC off", "AC 24 in my room", "geyser on
   for 20 minutes", "start the motor", "corridor lights off", "status") are understood
   by plain code. They answer instantly, need no model, and can't misread a
   command. The parser refuses to guess: "AC off" with no room goes to the model.
2. **Local model for the rest.** The model only picks a tool and its arguments
   (`control_device`, `list_devices`, `home_status`). The hub applies the same safety
   rules as its own automation and decides. The reply always ends with what the hub
   actually did ("THEA did: motor_main on: refused (no tank level yet)"), so the
   model can't claim an action that didn't happen.

The model server must be on the home network: THEA refuses any other address
unless `privacy.internet` is on. Serve it on `127.0.0.1` (the hub itself) or a
LAN address. Never expose it to the internet; llama-server and Ollama have no
login.

## Turn it on

In `home.json`:

```json
"assistant": {"llm_url": "http://127.0.0.1:8080/v1", "model": "local"}
```

Leave `llm_url` empty and THEA works with the parser alone.

**llama.cpp** (smallest and fastest on a Pi; see `deploy/llama.service`):

```bash
llama-server -m models/qwen2.5-1.5b-instruct-q8_0.gguf --jinja \
  --host 127.0.0.1 --port 8080 -c 4096 -t 4 --cache-reuse 256
```

`--jinja` turns on tool calling. `--cache-reuse` keeps THEA's fixed instructions
and tool list cached, so each request doesn't re-read them. This matters a lot on a
Pi, where reading the prompt is the slow part.

**Ollama** (easier to install): `ollama pull qwen2.5:1.5b`, then set
`"llm_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:1.5b"`.

## Quantization: what "FP8" means on this hardware

FP8 is an 8-bit floating-point format. It only runs faster on hardware with FP8
units: recent NVIDIA GPUs (RTX 40-series and newer, H100) and some datacentre
accelerators. **A Raspberry Pi's ARM processor has no FP8 arithmetic.** FP8
weights there would be converted back to bigger numbers before every calculation:
less memory, but no speed gain.

What the Pi *is* good at is 8-bit and 4-bit **integer** math. llama.cpp's
quantized formats use it:

| Format (GGUF) | Bits per weight | Quality vs. full size | Use it for |
|---|---|---|---|
| `Q8_0` | ~8.5 | practically the same (the CPU counterpart of FP8) | models up to ~1.5 B |
| `Q6_K` | ~6.6 | very close | a middle step |
| `Q4_K_M` | ~4.8 | small loss; usually fine for picking tools | 3-4 B models on a Pi |
| `Q3_K` and below | ≤3.5 | noticeably worse at tool calling | avoid |

On a CPU, generation speed is limited mainly by memory bandwidth, so fewer bits per
weight means faster replies. Pick by measurement, not by format name: run
`tools/bench_llm.py` for each file and keep the smallest that scores as well as the
largest.

If the home has a PC with an RTX 40-series (or newer) GPU, FP8 is real there:
run the model server on that PC (vLLM can serve FP8, and llama.cpp Q8_0 on the GPU
is simpler), and point `llm_url` at its LAN address.

## Pruning: what's worth doing

- **Unstructured pruning** (zeroing individual weights) doesn't speed anything up
  in llama.cpp on a CPU. The zeros are still stored and multiplied.
- **Structured pruning** (removing whole layers, heads or neurons) does make a
  model faster. But it needs a GPU and a retraining step (distillation) to recover
  quality, and it's easy to lose tool-calling ability.
- **The practical route** is to start from a model its makers have already pruned
  or distilled down to 0.5-4 B parameters. That's where most of the gain is.

What helps THEA more than pruning:

1. **The parser handles the common commands**, so most requests never reach a model.
2. **A short prompt.** THEA sends only the person's own device list and three tools,
   about 500 tokens. On a Pi, reading the prompt costs more than writing the answer.
3. **Prompt caching** (`--cache-reuse`), so the fixed part is read once.
4. **Later, a small fine-tune.** If the benchmark shows a model misses certain
   phrasings, a LoRA fine-tune on THEA's own examples (generated from the parser's
   commands plus Hindi/Telugu phrasings) improves a 1.5 B model more than pruning a
   bigger one would. It takes a GPU for an hour or so, once; the result still
   runs on the Pi.

## Which model

All the candidates below are instruction-tuned models that support tool calling.
Benchmark them on your own hardware; the figures here are rough guides only.

| Model | GGUF size (approx.) | Notes |
|---|---|---|
| Qwen2.5-1.5B-Instruct, `Q8_0` | ~1.6 GB | good first choice on a Pi 5; Apache-2.0 |
| Qwen3-1.7B, `Q8_0` | ~1.8 GB | newer; disable "thinking" for short replies |
| Llama-3.2-3B-Instruct, `Q4_K_M` | ~2.0 GB | stronger language; Llama community licence |
| Qwen2.5-3B-Instruct, `Q4_K_M` | ~1.9 GB | strong at tools, but a research-only licence: not for a product you sell |
| Qwen3-4B, `Q4_K_M` | ~2.5 GB | best of these at tools; slow on a Pi, fine on a PC |

**Check each model's licence before shipping THEA to other homes.**

THEA itself uses about 100 MB, so a Pi 5 with 4 GB fits a ~2 GB model. With 8 GB
there's room to spare. On a Pi 5's CPU, expect replies to take several seconds;
the first request after a restart takes longer while the prompt is cached. Measure
with:

```bash
python tools/bench_llm.py --url http://127.0.0.1:8080/v1 --model local
```

It prints, for each phrasing, whether the right device and action were chosen, the
time per request, and the generation speed (llama-server reports it).

## Safety, whatever the model

- The model can only call the three tools. Anything it switches passes through
  `thea/control.py`: no switching during a gas leak, no motor into a full tank or
  during a leak or power cut, the geyser always on a timer, other people's
  bedrooms only by their owner. The nodes' own hard limits apply on top.
- Names a node sends are restricted to letters, digits and `_ . : -`, so a hacked
  node can't slip instructions into the model's context.
- At most 4 model/tool rounds and 3 tool calls per round, one request per person at
  a time, and 20 requests a minute per person.

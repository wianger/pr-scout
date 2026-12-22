# 招聘要求里点名了哪些项目

2026-12-22 统计。国内 1207 个岗位、138 家公司（freehire.me 的公开接口，加腾讯招聘官网）；海外 424 个岗位、16 家公司（OpenAI、Anthropic、Together 等的官方招聘接口）。

| 项目 | 国内岗位（公司数） | 海外岗位 | 新人合并率 |
|---|---|---|---|
| PyTorch | 386（74） | 81 | 33% |
| vLLM | 238（44） | 57 | 14–17% |
| SGLang | 172（34） | 40 | 9–10% |
| TensorRT / TensorRT-LLM | 148（45） | 43 | 11% |
| Megatron | 127（32） | 17 | 20% |
| DeepSpeed | 108（31） | 13 | 46% |
| Triton | 95（36） | 34 | 29–31% |
| NCCL | 76（27） | 40 | 1% |
| TVM | 53（26） | 5 | 19% |
| MLIR / LLVM | 52（25）/ 35（16） | 14 / 4 | 40% |
| TileLang | 27（11） | 2 | 38% |
| veRL | 25（10） | 6 | 16% |
| Mooncake | 10（7） | 2 | 60% |
| llama.cpp | 10（7） | 0 | 29% |
| LMCache / NIXL / Dynamo | 5 / 4 / 5 | 3 / 1 / 10 | 27% / 39% / 68% |
| llm-compressor、ktransformers | 0 | 0 | 43% / 33% |

国内 204 个岗位提到开源贡献或开源经历。

## 直接点名的例子

- [DeepSeek 高性能算子/通信/编译器](https://freehire.me/jobs/gao-xing-neng-suan-zi-tong-xin-bian-yi-qi-gong-cheng-shi-deepseek-x5n5ahpe)：在 LLVM、NCCL、PyTorch 等大型开源软件中有深度贡献；熟悉 MLIR / TileLang / Triton 之一。
- [Moonshot 高性能计算](https://freehire.me/jobs/gao-xing-neng-ji-suan-gong-cheng-shi-moonshot-ai-twdin6cb)：NCCL、CUTLASS、Triton、TileLang、Megatron-LM、vLLM 等的贡献者优先。
- [阿里 KV Cache 存储](https://freehire.me/jobs/zhi-neng-yin-qing-kv-cache-cun-chu-xi-tong-kai-fa-hang-zhou-alibaba-group-y6teowoa)：给 vLLM / SGLang / Mooncake 贡献过 KVCache 相关 PR。
- [Moonshot 分布式存储](https://freehire.me/jobs/gao-xing-neng-fen-bu-shi-cun-chu-gong-cheng-shi-moonshot-ai-r573zblc)：KVCache 存储，要求 io_uring、NVMe、SPDK、RDMA。

## 局限

按关键词计数，国内每个检索词最多取 100 条，含社招和少量较旧的岗位；只能看相对多少。Triton 可能混入 Triton Inference Server。字节的岗位占国内近三分之一。

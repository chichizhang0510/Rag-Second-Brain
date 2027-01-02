---
title: LLM Inference and AI Infra Notes (Bilingual)
tags: [ai, bilingual, infra]
---

# LLM Inference & AI Infrastructure 笔记

## KV-Cache 与 PagedAttention 显存管理

在自回归解码（autoregressive decoding）阶段，模型每生成一个新 token 都需要计算与之前所有 token 的注意力，KV-Cache 通过缓存历史层的 Key 和 Value 张量，将单步计算复杂度从 O(n^2) 降为 O(n)，但代价是显存占用随上下文长度线性暴涨。vLLM 提出的 PagedAttention 借鉴操作系统的虚拟内存分页思想，将连续的 KV-Cache 切分为固定大小的非连续物理块（KV blocks），通过块表（block table）映射逻辑位置到物理显存，几乎消除了内部和外部显存碎片，显著提升并发 batch size。

## FlashAttention 与 IO 感知优化

标准自注意力机制需要把 N x N 的注意力权重矩阵完整写回高带宽显存（HBM）再读回片上高速缓存（SRAM），导致推理与训练受限于显存带宽而非算力（memory-bound）。FlashAttention 利用分块计算（tiling）和在线 Softmax 重缩放（online softmax rescaling），在 SRAM 中一次性完成 QK^T、Softmax 和乘 V 的融合计算，无需把庞大的 N x N 中间矩阵落盘到 HBM，既实现了精确等价的数值结果，又将显存复杂度降为 O(N)。

## LoRA 低秩微调与模型量化

LoRA（Low-Rank Adaptation）冻结预训练大模型的原始权重矩阵 W，仅在旁路注入两个小尺寸低秩矩阵 A 和 B（rank r 远小于隐藏维度 d），训练结束后可将 delta W = B * A 直接合并回原权重，从而在不增加推理延迟的前提下把可训练参数量缩减几个数量级。模型量化（如 INT8、INT4 / AWQ / GPTQ）则将 FP16/BF16 权重压缩为低比特整数以减少显存带宽压力，使 7B–14B 模型能够在消费级笔记本电脑上本地流畅运行。

"""V4.1 蒸馏学生模型网络结构与区域上下文精修网络定义。"""
from typing import Tuple

import numpy as np

from ..experts.expert_c_orf import ORF_FEAT_DIM

SEMANTIC_DIM = 4

def _normalize_feature_stats(feats: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    mean = np.nan_to_num(feats.mean(axis=0), nan=0.0).astype(np.float32)
    std = np.nan_to_num(feats.std(axis=0), nan=1.0).astype(np.float32)
    std = np.where(std < 1e-6, 1.0, std).astype(np.float32)
    return mean, std

def build_distilled_student_v4(
    feat_dim: int,
    feat_mean: np.ndarray,
    feat_std: np.ndarray,
    *,
    dna_channels: int = 160,
    orf_d_model: int = 128,
    orf_nhead: int = 4,
    orf_num_layers: int = 3,
    fusion_dim: int = 256,
    sem_dim: int = SEMANTIC_DIM,
    orf_feat_dim: int = ORF_FEAT_DIM,
    func_dim: int = 0,
):
    """构建 V4 高容量三模态隐式语义神经网络学生模型（支持 Masked Pooling、多任务输出与可选 9 维功能分区蒸馏头）。"""
    from ._v4_modules import DistilledStudentV4Net

    return DistilledStudentV4Net(
        feat_dim=feat_dim,
        feat_mean=feat_mean,
        feat_std=feat_std,
        dna_channels=dna_channels,
        orf_d_model=orf_d_model,
        orf_nhead=orf_nhead,
        orf_num_layers=orf_num_layers,
        fusion_dim=fusion_dim,
        sem_dim=sem_dim,
        orf_feat_dim=orf_feat_dim,
        func_dim=func_dim,
    )

REFINER_STEP_FEAT_DIM = 15

REFINER_CTX_AUG_DIM = 4

def build_region_context_refiner(
    in_dim: int = REFINER_STEP_FEAT_DIM,
    hidden_dim: int = 128,
    max_delta: float = 2.2,
    use_context_features: bool = True,
):
    """构建轻量跨窗上下文精修器：在 contig 滑窗序列上综合长程走势与邻域活性脉冲对比修正单窗 logit。"""
    import torch
    import torch.nn.functional as F
    from torch import nn

    proj_in_dim = in_dim + (REFINER_CTX_AUG_DIM if use_context_features else 0)

    class RegionContextRefiner(nn.Module):
        excl_kernel: torch.Tensor
        full_kernel: torch.Tensor

        def __init__(self):
            super().__init__()
            self.max_delta = float(max_delta)
            self.use_context_features = use_context_features
            if self.use_context_features:
                # 排除中心自身后的 7 窗（约 +/- 7.5 kb）邻居卷积核，显式刻画脉冲孤立性 vs 连续簇支撑
                excl_k = torch.tensor([[[1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0]]], dtype=torch.float32)
                full_k = torch.ones((1, 1, 7), dtype=torch.float32)
                self.register_buffer("excl_kernel", excl_k, persistent=False)
                self.register_buffer("full_kernel", full_k, persistent=False)
            self.in_proj = nn.Sequential(
                nn.Linear(proj_in_dim, hidden_dim),
                nn.LayerNorm(hidden_dim),
                nn.GELU(),
            )
            self.local_conv = nn.Sequential(
                nn.Conv1d(hidden_dim, hidden_dim, kernel_size=3, padding=1),
                nn.GELU(),
                nn.Conv1d(hidden_dim, hidden_dim, kernel_size=5, padding=2),
                nn.GELU(),
            )
            self.gru = nn.GRU(
                hidden_dim, hidden_dim // 2, num_layers=2, batch_first=True, bidirectional=True, dropout=0.15,
            )
            self.attn = nn.MultiheadAttention(embed_dim=hidden_dim, num_heads=4, dropout=0.1, batch_first=True)
            self.norm1 = nn.LayerNorm(hidden_dim)
            self.norm2 = nn.LayerNorm(hidden_dim)
            self.out_head = nn.Sequential(
                nn.Linear(hidden_dim, 64),
                nn.GELU(),
                nn.Dropout(0.15),
                nn.Linear(64, 1),
            )

        def _append_context_channels(self, step_feats, seq_lens):
            bsz, seq_len, _ = step_feats.shape
            if seq_lens is not None:
                valid = (torch.arange(seq_len, device=step_feats.device)[None, :] < seq_lens[:, None]).to(step_feats.dtype)
            else:
                valid = torch.ones((bsz, seq_len), dtype=step_feats.dtype, device=step_feats.device)

            p_win = step_feats[..., 1] * valid
            p_hall = step_feats[..., 6] * valid
            p_trnp = step_feats[..., 8] * valid

            excl_w = self.excl_kernel.to(dtype=step_feats.dtype)
            full_w = self.full_kernel.to(dtype=step_feats.dtype)
            neigh_sum = F.conv1d(p_win.unsqueeze(1), excl_w, padding=3).squeeze(1)
            neigh_cnt = F.conv1d(valid.unsqueeze(1), excl_w, padding=3).squeeze(1).clamp(min=1.0)
            neigh_p_mean = neigh_sum / neigh_cnt

            active_mask = (p_win >= 0.45).to(step_feats.dtype) * valid
            cluster_cnt = F.conv1d(active_mask.unsqueeze(1), full_w, padding=3).squeeze(1)
            total_cnt = F.conv1d(valid.unsqueeze(1), full_w, padding=3).squeeze(1).clamp(min=1.0)
            cluster_density = cluster_cnt / total_cnt

            local_max_hall = F.max_pool1d(p_hall.unsqueeze(1), kernel_size=5, stride=1, padding=2).squeeze(1)
            hall_minus_trnp = p_hall - p_trnp
            ctx = torch.stack([neigh_p_mean, cluster_density, local_max_hall, hall_minus_trnp], dim=-1)
            return torch.cat([step_feats, ctx], dim=-1)

        def forward(self, step_feats, raw_logits, seq_lens=None):
            """step_feats: (B, W, D), raw_logits: (B, W), return refined_logits: (B, W)."""
            bsz, seq_len, _ = step_feats.shape
            x_feats = self._append_context_channels(step_feats, seq_lens) if self.use_context_features else step_feats
            h0 = self.in_proj(x_feats)
            h_conv = h0 + self.local_conv(h0.permute(0, 2, 1)).permute(0, 2, 1)

            if seq_lens is not None and not torch.onnx.is_in_onnx_export():
                self.gru.flatten_parameters()
                packed = nn.utils.rnn.pack_padded_sequence(
                    h_conv, seq_lens.detach().cpu(), batch_first=True, enforce_sorted=False,
                )
                gru_p, _ = self.gru(packed)
                h_gru, _ = nn.utils.rnn.pad_packed_sequence(gru_p, batch_first=True, total_length=seq_len)
            else:
                h_gru, _ = self.gru(h_conv)
            h = self.norm1(h_conv + h_gru.to(h_conv.dtype))

            key_pad = None
            if seq_lens is not None:
                key_pad = torch.arange(seq_len, device=step_feats.device)[None, :] >= seq_lens[:, None]
            attn_out, _ = self.attn(h, h, h, key_padding_mask=key_pad, need_weights=False)
            h = self.norm2(h + attn_out)
            delta = torch.tanh(self.out_head(h).squeeze(-1)) * self.max_delta
            return raw_logits + delta

    return RegionContextRefiner()

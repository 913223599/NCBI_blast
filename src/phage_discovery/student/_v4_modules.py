"""V4.1 蒸馏学生模型 PyTorch 网络模块定义（仅在构建模型时按需延迟导入）。"""

from __future__ import annotations

import numpy as np
import torch
from torch import nn

from ..experts.expert_c_orf import MAX_ORFS_PER_WIN, ORF_FEAT_DIM
from ..features.window_features import SUB_BINS


class ResBlock1dMasked(nn.Module):
    def __init__(self, ch: int, dilation: int):
        super().__init__()
        self.conv1 = nn.Conv1d(ch, ch, kernel_size=5, padding=2 * dilation, dilation=dilation)
        self.bn1 = nn.BatchNorm1d(ch)
        self.conv2 = nn.Conv1d(ch, ch, kernel_size=5, padding=2 * dilation, dilation=dilation)
        self.bn2 = nn.BatchNorm1d(ch)
        self.act = nn.GELU()

    def forward(self, x, mask):
        h = self.act(self.bn1(self.conv1(x))) * mask
        h = self.bn2(self.conv2(h)) * mask
        return self.act(x + h) * mask


class OrfStream(nn.Module):
    def __init__(
        self,
        orf_feat_dim: int,
        orf_d_model: int,
        orf_nhead: int,
        orf_num_layers: int,
        fusion_dim: int,
    ):
        super().__init__()
        self.proj = nn.Sequential(
            nn.Linear(orf_feat_dim, orf_d_model),
            nn.LayerNorm(orf_d_model),
            nn.GELU(),
        )
        self.pos_emb = nn.Parameter(torch.randn(1, MAX_ORFS_PER_WIN, orf_d_model) * 0.02)
        enc_layer = nn.TransformerEncoderLayer(
            d_model=orf_d_model,
            nhead=orf_nhead,
            dim_feedforward=orf_d_model * 3,
            dropout=0.15,
            activation="gelu",
            batch_first=True,
            norm_first=True,
        )
        self.encoder = nn.TransformerEncoder(
            enc_layer, num_layers=orf_num_layers, enable_nested_tensor=False
        )
        self.attn_score = nn.Linear(orf_d_model, 1)
        self.out_proj = nn.Sequential(
            nn.Linear(orf_d_model * 3 + 1, fusion_dim),
            nn.LayerNorm(fusion_dim),
            nn.GELU(),
            nn.Dropout(0.15),
        )
        self.empty_emb = nn.Parameter(torch.zeros(1, fusion_dim))

    def forward(self, tokens, counts, return_seq: bool = False):
        bsz, seq_len, _ = tokens.shape
        pos = torch.arange(seq_len, device=tokens.device)[None, :]
        valid_mask = pos < counts[:, None]
        has_any = counts > 0

        h = self.proj(tokens) + self.pos_emb[:, :seq_len, :]
        safe_pad = (~valid_mask) & ((pos > 0) | has_any[:, None])
        h = self.encoder(h, src_key_padding_mask=safe_pad)

        vm = valid_mask.unsqueeze(-1).to(h.dtype)
        mean_pool = (h * vm).sum(dim=1) / vm.sum(dim=1).clamp(min=1.0)
        max_pool = h.masked_fill(~valid_mask.unsqueeze(-1), -1e4).max(dim=1).values
        max_pool = torch.where(has_any[:, None], max_pool, torch.zeros_like(max_pool))
        attn_logits = self.attn_score(h).squeeze(-1).masked_fill(~valid_mask, -1e4)
        attn_w = torch.softmax(attn_logits, dim=-1).unsqueeze(-1)
        attn_pool = torch.where(has_any[:, None], (h * attn_w).sum(dim=1), torch.zeros_like(mean_pool))

        count_feat = torch.log1p(counts.float()).unsqueeze(-1)
        emb = self.out_proj(torch.cat([mean_pool, max_pool, attn_pool, count_feat], dim=-1))
        empty = self.empty_emb.expand(bsz, -1).to(emb.dtype)
        out_emb = torch.where(has_any[:, None], emb, empty)
        if return_seq:
            return out_emb, h * vm
        return out_emb


class DistilledStudentV4Net(nn.Module):
    feat_mean: torch.Tensor
    feat_std: torch.Tensor

    def __init__(
        self,
        feat_dim: int,
        feat_mean: np.ndarray,
        feat_std: np.ndarray,
        *,
        dna_channels: int = 160,
        orf_d_model: int = 128,
        orf_nhead: int = 4,
        orf_num_layers: int = 3,
        fusion_dim: int = 256,
        sem_dim: int = 4,
        orf_feat_dim: int = ORF_FEAT_DIM,
        func_dim: int = 0,
    ):
        super().__init__()
        self.orf_feat_dim = int(orf_feat_dim)
        self.func_dim = max(0, int(func_dim))
        self.register_buffer("feat_mean", torch.tensor(feat_mean, dtype=torch.float32))
        self.register_buffer("feat_std", torch.tensor(feat_std, dtype=torch.float32))

        self.dna_stem = nn.Sequential(
            nn.Conv1d(4, dna_channels, kernel_size=15, padding=7),
            nn.BatchNorm1d(dna_channels),
            nn.GELU(),
            nn.MaxPool1d(4),
        )
        self.dna_stage1 = nn.ModuleList([ResBlock1dMasked(dna_channels, 2 ** (i % 3)) for i in range(3)])
        self.dna_down2 = nn.Sequential(
            nn.Conv1d(dna_channels, dna_channels, kernel_size=9, padding=4),
            nn.BatchNorm1d(dna_channels),
            nn.GELU(),
            nn.MaxPool1d(5),
        )
        self.dna_stage2 = nn.ModuleList([ResBlock1dMasked(dna_channels, 2 ** (i % 3)) for i in range(3)])
        self.dna_gru = nn.GRU(
            dna_channels,
            dna_channels // 2,
            num_layers=2,
            batch_first=True,
            bidirectional=True,
            dropout=0.15,
        )
        self.dna_proj = nn.Sequential(
            nn.Linear(dna_channels * 2, fusion_dim),
            nn.LayerNorm(fusion_dim),
            nn.GELU(),
            nn.Dropout(0.15),
        )

        self.orf_stream = OrfStream(
            orf_feat_dim=self.orf_feat_dim,
            orf_d_model=orf_d_model,
            orf_nhead=orf_nhead,
            orf_num_layers=orf_num_layers,
            fusion_dim=fusion_dim,
        )

        self.tab_in = nn.Sequential(
            nn.Linear(feat_dim, fusion_dim),
            nn.LayerNorm(fusion_dim),
            nn.GELU(),
            nn.Dropout(0.15),
        )
        self.tab_res = nn.Sequential(
            nn.Linear(fusion_dim, fusion_dim),
            nn.LayerNorm(fusion_dim),
            nn.GELU(),
            nn.Dropout(0.15),
            nn.Linear(fusion_dim, fusion_dim),
            nn.LayerNorm(fusion_dim),
        )
        self.tab_act = nn.GELU()

        self.modal_gate = nn.Sequential(
            nn.Linear(fusion_dim * 3, 128),
            nn.GELU(),
            nn.Linear(128, 3),
        )
        self.fusion_mlp = nn.Sequential(
            nn.Linear(fusion_dim * 3, fusion_dim * 2),
            nn.LayerNorm(fusion_dim * 2),
            nn.GELU(),
            nn.Dropout(0.20),
            nn.Linear(fusion_dim * 2, fusion_dim),
            nn.LayerNorm(fusion_dim),
            nn.GELU(),
        )

        self.sem_head = nn.Sequential(
            nn.Linear(fusion_dim, 96),
            nn.GELU(),
            nn.Linear(96, sem_dim),
        )
        if self.func_dim > 0:
            self.func_head = nn.Sequential(
                nn.Linear(fusion_dim, 128),
                nn.GELU(),
                nn.Linear(128, self.func_dim),
            )
            self.orf_phage_head = nn.Linear(orf_d_model, 1)
            self.orf_func_head = nn.Sequential(
                nn.Linear(orf_d_model, 96),
                nn.GELU(),
                nn.Linear(96, self.func_dim),
            )
            self.func_win_residual = nn.Linear(self.func_dim, 1)
            nn.init.zeros_(self.func_win_residual.weight)
            nn.init.zeros_(self.func_win_residual.bias)
        self.win_head = nn.Sequential(
            nn.Linear(fusion_dim + sem_dim, 128),
            nn.GELU(),
            nn.Dropout(0.15),
            nn.Linear(128, 1),
        )
        self.sub_pool = nn.AdaptiveAvgPool1d(SUB_BINS)
        self.sub_cond = nn.Linear(fusion_dim, dna_channels)
        self.sub_head = nn.Sequential(
            nn.Conv1d(dna_channels, 64, kernel_size=3, padding=1),
            nn.GELU(),
            nn.Conv1d(64, 1, kernel_size=1),
        )

    def _forward_dna_branch(self, dna, lengths):
        _, _, max_seq = dna.shape
        dna_pos = torch.arange(max_seq, device=dna.device)[None, :]
        dna_in_mask = (dna_pos < lengths[:, None]).unsqueeze(1).to(dna.dtype)
        x = dna * dna_in_mask

        h1 = self.dna_stem(x)
        t1 = h1.shape[-1]
        v1 = torch.clamp((lengths.float() / 4.0).floor().long(), min=1, max=t1)
        mask1 = (torch.arange(t1, device=h1.device)[None, :] < v1[:, None]).unsqueeze(1).to(h1.dtype)
        h1 = h1 * mask1
        for blk in self.dna_stage1:
            h1 = blk(h1, mask1)

        h2 = self.dna_down2(h1)
        t2 = h2.shape[-1]
        v2 = torch.clamp((lengths.float() / 20.0).floor().long(), min=1, max=t2)
        mask2 = (torch.arange(t2, device=h2.device)[None, :] < v2[:, None]).unsqueeze(1).to(h2.dtype)
        h2 = h2 * mask2
        for blk in self.dna_stage2:
            h2 = blk(h2, mask2)

        seq_in = h2.permute(0, 2, 1)
        if not torch.onnx.is_in_onnx_export():
            self.dna_gru.flatten_parameters()
            packed = nn.utils.rnn.pack_padded_sequence(
                seq_in, v2.detach().cpu(), batch_first=True, enforce_sorted=False
            )
            packed_out, _ = self.dna_gru(packed)
            gru_out, _ = nn.utils.rnn.pad_packed_sequence(packed_out, batch_first=True, total_length=t2)
        else:
            gru_out, _ = self.dna_gru(seq_in)
        h2 = (h2 + gru_out.permute(0, 2, 1).to(h2.dtype)) * mask2

        mean_pool = (h2 * mask2).sum(dim=-1) / mask2.sum(dim=-1).clamp(min=1.0)
        max_pool = h2.masked_fill(mask2 == 0, -1e4).max(dim=-1).values
        e_dna = self.dna_proj(torch.cat([mean_pool, max_pool], dim=-1))
        return e_dna, h2

    def _forward_backbone_impl(
        self,
        dna,
        tab,
        lengths=None,
        orf_tokens=None,
        orf_counts=None,
        *,
        return_orf_seq: bool = False,
    ):
        bsz, _, max_seq = dna.shape
        if lengths is None:
            lengths = torch.full((bsz,), max_seq, dtype=torch.long, device=dna.device)
        if orf_tokens is None:
            orf_tokens = torch.zeros(
                (bsz, MAX_ORFS_PER_WIN, self.orf_feat_dim), dtype=dna.dtype, device=dna.device
            )
        if orf_counts is None:
            orf_counts = torch.zeros((bsz,), dtype=torch.long, device=dna.device)

        e_dna, h_seq = self._forward_dna_branch(dna, lengths)
        if return_orf_seq:
            e_orf, h_orf_seq = self.orf_stream(orf_tokens, orf_counts, return_seq=True)
        else:
            e_orf = self.orf_stream(orf_tokens, orf_counts, return_seq=False)
            h_orf_seq = None

        tab_norm = (tab - self.feat_mean) / self.feat_std
        e_tab0 = self.tab_in(tab_norm)
        e_tab = self.tab_act(e_tab0 + self.tab_res(e_tab0))

        cat_emb = torch.cat([e_dna, e_orf, e_tab], dim=-1)
        weights = torch.softmax(self.modal_gate(cat_emb), dim=-1)
        gated = torch.cat(
            [
                e_dna * (1.0 + weights[:, 0:1]),
                e_orf * (1.0 + weights[:, 1:2]),
                e_tab * (1.0 + weights[:, 2:3]),
            ],
            dim=-1,
        )
        h_fused = self.fusion_mlp(gated)
        return h_seq, h_fused, h_orf_seq

    def _forward_backbone(
        self,
        dna,
        tab,
        lengths=None,
        orf_tokens=None,
        orf_counts=None,
    ):
        """保持向后兼容的 2 元组主干接口（供 v4_sub_head 等外部调用方解包）。"""
        h_seq, h_fused, _ = self._forward_backbone_impl(
            dna,
            tab,
            lengths=lengths,
            orf_tokens=orf_tokens,
            orf_counts=orf_counts,
            return_orf_seq=False,
        )
        return h_seq, h_fused

    def forward(
        self,
        dna,
        tab,
        lengths=None,
        orf_tokens=None,
        orf_counts=None,
        return_aux: bool = False,
    ):
        need_orf_seq = self.func_dim > 0 and return_aux
        h_seq, h_fused, h_orf_seq = self._forward_backbone_impl(
            dna,
            tab,
            lengths=lengths,
            orf_tokens=orf_tokens,
            orf_counts=orf_counts,
            return_orf_seq=need_orf_seq,
        )

        sem_logits = self.sem_head(h_fused)
        win_logit = self.win_head(torch.cat([h_fused, torch.sigmoid(sem_logits)], dim=-1)).squeeze(-1)

        func_logits = None
        orf_phage_logits = None
        orf_func_logits = None
        if self.func_dim > 0:
            func_logits = self.func_head(h_fused)
            win_logit = win_logit + self.func_win_residual(torch.sigmoid(func_logits)).squeeze(-1)
            if h_orf_seq is not None:
                orf_phage_logits = self.orf_phage_head(h_orf_seq).squeeze(-1)
                orf_func_logits = self.orf_func_head(h_orf_seq)

        sub_feat = self.sub_pool(h_seq) + self.sub_cond(h_fused).unsqueeze(-1)
        sub_logits = self.sub_head(sub_feat).squeeze(1)

        if return_aux:
            out_dict = {
                "win_logit": win_logit,
                "sub_logits": sub_logits,
                "sem_logits": sem_logits,
                "win_emb": h_fused,
            }
            if func_logits is not None:
                out_dict["func_logits"] = func_logits
            if orf_phage_logits is not None:
                out_dict["orf_phage_logits"] = orf_phage_logits
            if orf_func_logits is not None:
                out_dict["orf_func_logits"] = orf_func_logits
            return out_dict
        return win_logit, sub_logits

// -*- coding: utf-8 -*-
/**
 * 序列生物信息学计算工具 (GC 含量、GC Skew 偏斜度、ORF、限制性内切酶)
 */
import {
  buildCircularSplitBand,
  buildCircularWaveform,
  computeSequenceWindowBins,
} from "../../../../../utils/genomeTrackKernel";

export interface GCPathsResult {
  gcPathData: string;
  gcHighPathData: string;
  gcLowPathData: string;
  gcSkewPosPathData: string;
  gcSkewNegPathData: string;
  gcBaselineRadius: number;
  skewBaselineRadius: number;
}

export function calculateGC(
  rawSequence: string,
  gcBounds: { innerR: number; outerR: number },
  skewBounds: { innerR: number; outerR: number }
): GCPathsResult {
  const len = rawSequence.length;
  const midGC = (gcBounds.innerR + gcBounds.outerR) / 2;
  const midSkew = (skewBounds.innerR + skewBounds.outerR) / 2;

  if (!len) {
    return {
      gcPathData: "",
      gcHighPathData: "",
      gcLowPathData: "",
      gcSkewPosPathData: "",
      gcSkewNegPathData: "",
      gcBaselineRadius: midGC,
      skewBaselineRadius: midSkew
    };
  }

  const bins = computeSequenceWindowBins(rawSequence, 400);
  const gcBand = buildCircularSplitBand({
    samples: bins.map((b) => ({ startBp: b.startBp, endBp: b.endBp, value: b.gcDiff })),
    totalLen: len,
    innerR: gcBounds.innerR,
    outerR: gcBounds.outerR,
    maxAbsVal: 0.35
  });
  const skewBand = buildCircularSplitBand({
    samples: bins.map((b) => ({ startBp: b.startBp, endBp: b.endBp, value: b.gcSkew })),
    totalLen: len,
    innerR: skewBounds.innerR,
    outerR: skewBounds.outerR,
    maxAbsVal: 1
  });
  const gcPathData = buildCircularWaveform({
    samples: bins.map((b) => ({ bp: b.midBp, value: b.gcDiff / 0.35 })),
    totalLen: len,
    baseRadius: midGC,
    amplitude: (gcBounds.outerR - gcBounds.innerR) / 2,
    minVal: -1,
    maxVal: 1,
    minRadius: gcBounds.innerR,
    maxRadius: gcBounds.outerR,
    minSamples: 1
  });

  return {
    gcPathData,
    gcHighPathData: gcBand.posPath,
    gcLowPathData: gcBand.negPath,
    gcSkewPosPathData: skewBand.posPath,
    gcSkewNegPathData: skewBand.negPath,
    gcBaselineRadius: gcBand.baselineRadius,
    skewBaselineRadius: skewBand.baselineRadius
  };
}

export interface EnzymeSiteFeature {
  name: string;
  type: "Enzyme";
  start: number;
  end: number;
  color: string;
  strand: "+";
  labelLevel?: number;
}

export function calculateEnzymes(rawSequence: string): EnzymeSiteFeature[] {
  const seq = rawSequence.toUpperCase();
  const enzymesList = [
    { name: "EcoRI", site: "GAATTC", color: "#ef4444" },
    { name: "BamHI", site: "GGATCC", color: "#f97316" },
    { name: "HindIII", site: "AAGCTT", color: "#eab308" },
    { name: "NotI", site: "GCGGCCGC", color: "#10b981" },
    { name: "XhoI", site: "CTCGAG", color: "#06b6d4" },
    { name: "NcoI", site: "CCATGG", color: "#3b82f6" },
    { name: "PstI", site: "CTGCAG", color: "#8b5cf6" },
    { name: "SalI", site: "GTCGAC", color: "#ec4899" }
  ];

  const results: EnzymeSiteFeature[] = [];
  for (const enz of enzymesList) {
    let pos = seq.indexOf(enz.site);
    let count = 0;
    while (pos !== -1 && count < 20) {
      results.push({
        name: enz.name,
        type: "Enzyme",
        start: pos + 1,
        end: pos + enz.site.length,
        color: enz.color,
        strand: "+"
      });
      pos = seq.indexOf(enz.site, pos + 1);
      count++;
    }
  }
  return results.sort((a, b) => a.start - b.start);
}

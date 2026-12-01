# -*- coding: utf-8 -*-
"""
宿主分类群（Host Genus -> Phylum）规范映射模块
用于宏观噬菌体环形树（类 ViPTree 双色带模式）的外圈 Host group 分组统计与稳定配色。
"""
import logging
from functools import lru_cache
from typing import Dict, Optional

logger = logging.getLogger(__name__)

HOST_GROUP_COLORS: Dict[str, str] = {
    "Pseudomonadota": "#4C956C",
    "Actinomycetota": "#577590",
    "Bacillota": "#7B6D8D",
    "Bacteroidota": "#C08552",
    "Cyanobacteriota": "#2A9D8F",
    "Campylobacterota": "#D4A373",
    "Mycoplasmatota": "#457B9D",
    "Fusobacteriota": "#B56576",
    "Spirochaetota": "#9A6B99",
    "Chlamydiota": "#6D597A",
    "Deinococcota": "#4A7C9B",
    "Verrucomicrobiota": "#6B9080",
    "Archaea": "#6C757D",
    "Others": "#CBD5E1",
}

_UNKNOWN_TOKENS = frozenset(
    {
        "",
        "unspecified",
        "unclassified",
        "unknown",
        "na",
        "n/a",
        "none",
        "nan",
        "-",
        "uncultured",
        "metagenome",
    }
)

_PHYLUM_GENERA: Dict[str, tuple[str, ...]] = {
    "Pseudomonadota": (
        "escherichia",
        "vibrio",
        "klebsiella",
        "pseudomonas",
        "salmonella",
        "enterobacteria",
        "acinetobacter",
        "ralstonia",
        "erwinia",
        "aeromonas",
        "yersinia",
        "shigella",
        "xanthomonas",
        "burkholderia",
        "rhizobium",
        "pectobacterium",
        "stenotrophomonas",
        "enterobacter",
        "serratia",
        "rheinheimera",
        "citrobacter",
        "proteus",
        "cronobacter",
        "caulobacter",
        "pelagibacter",
        "liberibacter",
        "rhodobacter",
        "achromobacter",
        "pseudoalteromonas",
        "shewanella",
        "agrobacterium",
        "bordetella",
        "brucella",
        "dickeya",
        "edwardsiella",
        "haemophilus",
        "morganella",
        "pantoea",
        "pasteurella",
        "providencia",
        "psychrobacter",
        "roseobacter",
        "sinorhizobium",
        "sphingomonas",
        "alteromonas",
        "azospirillum",
        "dinoroseobacter",
        "halomonas",
        "marinobacter",
        "mesorhizobium",
        "neisseria",
        "paracoccus",
        "photobacterium",
        "pseudovibrio",
        "ruegeria",
        "sulfitobacter",
        "xylella",
        "bartonella",
        "coxiella",
        "legionella",
        "francisella",
        "moraxella",
        "kluyvera",
        "hafnia",
        "raoultella",
        "lelliottia",
        "ewingella",
        "proteobacteria",
        "pseudomonadota",
    ),
    "Actinomycetota": (
        "mycobacterium",
        "gordonia",
        "microbacterium",
        "arthrobacter",
        "streptomyces",
        "propionibacterium",
        "cutibacterium",
        "rhodococcus",
        "corynebacterium",
        "bifidobacterium",
        "actinoplanes",
        "brevibacterium",
        "cellulomonas",
        "clavibacter",
        "curtobacterium",
        "kocuria",
        "leifsonia",
        "nocardia",
        "rathayibacter",
        "rothia",
        "saccharopolyspora",
        "salinispora",
        "tsukamurella",
        "actinomyces",
        "actinobacteria",
        "actinomycetota",
    ),
    "Bacillota": (
        "streptococcus",
        "staphylococcus",
        "bacillus",
        "lactococcus",
        "enterococcus",
        "listeria",
        "clostridium",
        "lactobacillus",
        "paenibacillus",
        "brochothrix",
        "clostridioides",
        "geobacillus",
        "leuconostoc",
        "lysinibacillus",
        "oenococcus",
        "pediococcus",
        "weissella",
        "limosilactobacillus",
        "lactiplantibacillus",
        "lacticaseibacillus",
        "ligilactobacillus",
        "brevibacillus",
        "anoxybacillus",
        "alicyclobacillus",
        "exiguobacterium",
        "macrococcus",
        "oceanobacillus",
        "thermoanaerobacterium",
        "veillonella",
        "faecalibacterium",
        "ruminococcus",
        "roseburia",
        "eubacterium",
        "blautia",
        "coprococcus",
        "firmicutes",
        "bacillota",
    ),
    "Bacteroidota": (
        "flavobacterium",
        "bacteroides",
        "salinibacter",
        "cellulophaga",
        "chryseobacterium",
        "cytophaga",
        "elizabethkingia",
        "parabacteroides",
        "prevotella",
        "porphyromonas",
        "polaribacter",
        "riemerella",
        "tenacibaculum",
        "winogradskyella",
        "phocaeicola",
        "sphingobacterium",
        "capnocytophaga",
        "alistipes",
        "odoribacter",
        "bacteroidetes",
        "bacteroidota",
    ),
    "Cyanobacteriota": (
        "synechococcus",
        "prochlorococcus",
        "microcystis",
        "anabaena",
        "nostoc",
        "planktothrix",
        "cyanobium",
        "dolichospermum",
        "lyngbya",
        "nodularia",
        "phormidium",
        "arthrospira",
        "spirulina",
        "trichodesmium",
        "acaryochloris",
        "cyanobacteria",
        "cyanobacteriota",
    ),
    "Campylobacterota": (
        "campylobacter",
        "helicobacter",
        "arcobacter",
        "sulfurovum",
        "wolinella",
        "campylobacterota",
    ),
    "Mycoplasmatota": (
        "mycoplasma",
        "spiroplasma",
        "acholeplasma",
        "mesoplasma",
        "mycoplasmatota",
    ),
    "Fusobacteriota": (
        "fusobacterium",
        "fusobacteriota",
    ),
    "Spirochaetota": (
        "borrelia",
        "leptospira",
        "treponema",
        "brachyspira",
        "spirochaetota",
    ),
    "Chlamydiota": (
        "chlamydia",
        "chlamydiota",
    ),
    "Deinococcota": (
        "thermus",
        "deinococcus",
        "deinococcota",
    ),
    "Verrucomicrobiota": (
        "akkermansia",
        "verrucomicrobium",
        "verrucomicrobiota",
    ),
    "Archaea": (
        "sulfolobus",
        "halorubrum",
        "haloarcula",
        "halobacterium",
        "haloferax",
        "haloquadratum",
        "methanobacterium",
        "methanothermobacter",
        "pyrococcus",
        "thermococcus",
        "acidianus",
        "metallosphaera",
        "natrinema",
        "natrialba",
        "pyrobaculum",
        "thermoproteus",
        "stygiolobus",
        "archaea",
    ),
}

_GENUS_TO_PHYLUM: Dict[str, str] = {
    genus: phylum
    for phylum, genera in _PHYLUM_GENERA.items()
    for genus in genera
}


@lru_cache(maxsize=2048)
def _cached_lineage_phylum(query: str) -> str:
    """带缓存的本地 NCBI Taxonomy 谱系门级查询（由调用方确保 provider.is_ready）"""
    from src.utils.taxonomy_provider import get_taxonomy_provider

    lineage = get_taxonomy_provider().get_lineage_details(query)
    if not lineage:
        return ""

    phylum_name = ""
    for node in lineage:
        rank = (node.get("rank") or "").lower()
        name = (node.get("name") or "").strip()
        if name.lower() == "archaea" and rank in ("domain", "superkingdom", "no rank"):
            return "Archaea"
        if rank == "phylum" and name:
            phylum_name = name
    return phylum_name


def _lookup_phylum_via_taxonomy(query: str) -> str:
    """延迟导入 TaxonomyProvider 查询真实门级归属；未就绪或未命中返回空串以触发静态表回退"""
    try:
        from src.utils.taxonomy_provider import get_taxonomy_provider

        provider = get_taxonomy_provider()
        if not provider.is_ready:
            return ""
        return _cached_lineage_phylum(query)
    except Exception as exc:
        logger.debug("宿主门级 Taxonomy 查询回退静态表 (%s): %s", query, exc)
        return ""


def map_host_to_phylum(host: Optional[str]) -> str:
    """将宿主描述/属名规范化映射为细菌门（Phylum）或 Archaea / Others；未知宿主返回空串。"""
    raw = (host or "").strip()
    if raw.lower() in _UNKNOWN_TOKENS:
        return ""
    tokens = [tok.strip("[](),;") for tok in raw.split() if tok.strip("[](),;")]
    if not tokens:
        return ""
    is_candidatus = tokens[0].lower() == "candidatus" and len(tokens) > 1
    target = tokens[1].lower() if is_candidatus else tokens[0].lower()
    if target in _UNKNOWN_TOKENS:
        return ""

    tax_query = f"Candidatus {tokens[1]}" if is_candidatus else tokens[0]
    phylum = _lookup_phylum_via_taxonomy(tax_query)
    if phylum:
        return phylum

    return _GENUS_TO_PHYLUM.get(target, "Others")


def get_host_group_color(group: str) -> str:
    """返回宿主分类群对应的稳定发表配色。"""
    return HOST_GROUP_COLORS.get(group, "#6b7280")

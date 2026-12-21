import csv
import logging
import os
import re
from contextlib import closing
import sqlite3
import threading
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.core.blast_utils import extract_latin_genus


class TranslationDataManager:
    """
    翻译数据管理器
    负责管理翻译数据的加载、存储和检索 - SQLite 后端
    """

    def preload(self):
        """
        [启动优化] 在 GUI 启动前确保数据库就绪。
        仅在首次运行或数据库由于损坏被重置时才显示迁移提示。
        """
        self._init_db()
        self._check_and_migrate_with_progress()

    def _check_and_migrate_with_progress(self):
        """带进度显示的迁移逻辑"""
        if self._get_count() > 0:
            return

        print("\n[!] 检测到新环境，正在将预置词库同步到 SQLite 数据库...", flush=True)

        csv_files = [
            self.project_root / "translation_data.csv",
            self.project_root / "predefined_terms.csv"
        ]
        
        total_files = sum(1 for f in csv_files if f.exists())
        if total_files == 0:
            return

        processed_files = 0
        migrated_count = 0

        for csv_file in csv_files:
            if csv_file.exists():
                processed_files += 1
                try:
                    # 预读总行数以显示进度
                    with open(csv_file, 'r', encoding='utf-8') as f:
                        line_count = sum(1 for _ in f) - 1 # exclude header
                    
                    with open(csv_file, 'r', encoding='utf-8') as f:
                        reader = csv.DictReader(f)
                        current_row = 0
                        for row in reader:
                            current_row += 1
                            english = row.get('english', '').strip()
                            chinese = row.get('chinese', '').strip()
                            category = row.get('category', 'other').strip() or 'other'
                            
                            if english and chinese:
                                if self._insert_if_not_exists(english, chinese, category, "migration"):
                                    migrated_count += 1
                            
                            # 每 100 行显式一次进度，避免性能损耗
                            if current_row % 100 == 0:
                                pct = int((current_row / line_count) * 100)
                                sys.stdout.write(f"\r -> [{processed_files}/{total_files}] 正在迁移 {csv_file.name}: {pct}%")
                                sys.stdout.flush()
                        
                        sys.stdout.write(f"\r -> [{processed_files}/{total_files}] 正在迁移 {csv_file.name}: 100% [完成]\n")
                        sys.stdout.flush()
                except Exception as e:
                    logging.error(f"迁移文件 {csv_file.name} 时出错: {e}")
        
        if migrated_count > 0:
            logging.info(f"数据迁移完成，共导入 {migrated_count} 条记录")

    def __init__(self):
        """
        初始化翻译数据管理器
        """
        # 强制使用固定文件名，防止外部传入非法路径（如 CSV 路径）导致锁冲突
        db_file = "translations.db"
        backup_file = "translations_backup.db"
        
        # 使用项目根目录为基准
        self.project_root = Path(__file__).resolve().parents[3]
        self.db_path = self.project_root / db_file
        self.backup_path = self.project_root / backup_file
        
        logging.info(f"翻译数据库初始化: A={self.db_path.name}, B={self.backup_path.name}")
        
        self._lock = threading.Lock()
        self._cache: Dict[str, dict] = {}
        self._cache_max_size = 50000
        self._closed = False
        
        # 1. 启动时的冷热备份恢复检查
        self._startup_recovery()
        
        # 2. 初始化数据库 (确保表结构)
        self._init_db()
        
        # [OPT] 持久化连接优化：在 Windows 下频繁 connect 会导致显著卡顿。
        # 使用单个持久连接并配合现有锁进行线程隔离。
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row # 使结果可通过列名访问
        
        # 3. 首次启动时自动迁移旧数据
        self._check_and_migrate_with_progress()

    def _check_integrity(self, path: Path) -> bool:
        """检查 SQLite 文件的完整性"""
        if not path.exists():
            return False
        try:
            with closing(sqlite3.connect(path)) as conn:
                cursor = conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                result = cursor.fetchone()[0]
                return result == "ok"
        except Exception as exc:
            logging.debug(f"检查词典库完整性失败 ({path}): {exc}")
            return False

    def _sync_files(self, src: Path, dst: Path):
        """使用 SQLite 在线备份 API 安全同步数据库文件（兼容 WAL 模式并原子替换）"""
        if not src.exists():
            return
        tmp_dst = dst.with_suffix(f"{dst.suffix}.tmp")
        try:
            with closing(sqlite3.connect(src)) as src_conn:
                with closing(sqlite3.connect(tmp_dst)) as dst_conn:
                    src_conn.backup(dst_conn)
                    dst_conn.commit()
            os.replace(tmp_dst, dst)
            logging.info(f"数据库同步成功: {src.name} -> {dst.name}")
        except Exception as e:
            logging.error(f"同步数据库失败: {e}")
            try:
                if tmp_dst.exists():
                    tmp_dst.unlink()
            except OSError as cleanup_err:
                logging.debug(f"清理临时备份文件失败 ({tmp_dst}): {cleanup_err}")

    def _startup_recovery(self):
        """
        [冷热备份策略] 启动阶段的健康诊断与同步
        根据 A (热库) 和 B (冷库) 的健康状况决定同步方向
        """
        # 1. 检查物理存在但不健康的文件，主动清理
        if self.db_path.exists() and not self._check_integrity(self.db_path):
            logging.warning(f"检测到热库 A ({self.db_path.name}) 损坏，正在清理...")
            try:
                os.remove(self.db_path)
            except Exception as e:
                logging.error(f"无法删除损坏的热库文件: {e}")

        if self.backup_path.exists() and not self._check_integrity(self.backup_path):
            logging.warning(f"检测到冷库 B ({self.backup_path.name}) 损坏，正在清理...")
            try:
                os.remove(self.backup_path)
            except Exception as e:
                logging.error(f"无法删除损坏的冷库文件: {e}")

        # 2. 重新评估健康状态
        a_healthy = self._check_integrity(self.db_path)
        b_healthy = self._check_integrity(self.backup_path)

        logging.info(f"启动自愈诊断: 库A稳定={a_healthy}, 库B稳定={b_healthy}")

        # 情况1: 热库丢失/损坏已删，冷库完好 -> 从冷库恢复 A
        if not a_healthy and b_healthy:
            logging.warning("正在从稳定备份库 B 恢复数据到 A...")
            self._sync_files(self.backup_path, self.db_path)
        
        # 情况2: 热库完好，冷库丢失/损坏已删 -> 将 A 同步到 B 建立备份
        elif a_healthy and not b_healthy:
            logging.info("正在将当前热库 A 同步到冷库 B...")
            self._sync_files(self.db_path, self.backup_path)
            
        # 情况3: 两者均完好，但可能 B 更“全” (异常退出兜底)
        elif a_healthy and b_healthy:
            a_count = self._get_count_direct(self.db_path)
            b_count = self._get_count_direct(self.backup_path)
            if b_count > a_count:
                logging.warning(f"检测到冷库 B 条目 ({b_count}) 多于 A ({a_count})，执行恢复")
                self._sync_files(self.backup_path, self.db_path)
        
        # 情况4: 两者均不存在 -> 由后续 _init_db 创建并 _check_and_migrate 迁移

    def _get_count_direct(self, path: Path) -> int:
        """直接从指定路径获取行数，不使用实例连接"""
        try:
            with closing(sqlite3.connect(path)) as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT COUNT(*) FROM translations')
                return cursor.fetchone()[0]
        except Exception as exc:
            logging.debug(f"直接读取词典库条目数失败 ({path}): {exc}")
            return 0

    def close(self) -> None:
        """显式关闭持久连接并清理资源（可重入）"""
        with self._lock:
            if getattr(self, "_closed", False):
                return
            self._closed = True
            conn = getattr(self, "_conn", None)
            if conn is not None:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except Exception as exc:
                    logging.debug(f"关闭前 WAL checkpoint 跳过: {exc}")
                try:
                    conn.close()
                except Exception as exc:
                    logging.debug(f"关闭词典库持久连接异常: {exc}")

    def reopen_after_external_replace(self) -> None:
        """外部恢复覆盖 translations.db 后，安全关闭旧连接、清空缓存并同步冷备库。"""
        with self._lock:
            conn = getattr(self, "_conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception as exc:
                    logging.debug(f"重开前关闭旧词典库连接跳过: {exc}")
            self._cache.clear()
            self._closed = False
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            if self._check_integrity(self.db_path):
                self._sync_files(self.db_path, self.backup_path)

    def prepare_shutdown(self):
        """
        [冷热备份策略] 应用退出前的同步钩子
        先执行 WAL checkpoint 再通过 SQLite backup API 将最新热库 A 安全同步到冷备库 B
        """
        logging.info("执行应用关闭同步逻辑 (A -> B)...")
        with self._lock:
            conn = getattr(self, "_conn", None)
            if conn is not None and not getattr(self, "_closed", False):
                try:
                    conn.commit()
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except Exception as exc:
                    logging.warning(f"退出前 WAL checkpoint 异常: {exc}")
            self._sync_files(self.db_path, self.backup_path)

    def _init_db(self):
        """初始化 SQLite 数据库表结构并启用 WAL 模式"""
        with self._lock:
            try:
                with closing(sqlite3.connect(self.db_path)) as conn:
                    cursor = conn.cursor()
                    # 开启 WAL 模式与正常同步级别，提升并发读写性能与抗锁能力
                    try:
                        cursor.execute('PRAGMA journal_mode=WAL;')
                        cursor.execute('PRAGMA synchronous=NORMAL;')
                    except sqlite3.OperationalError as pragma_err:
                        logging.warning(f"跳过 WAL 模式设置（可能为只读连接）: {pragma_err}")

                    # english 为规范化后的原文，作为主键
                    cursor.execute('''
                        CREATE TABLE IF NOT EXISTS translations (
                            english TEXT PRIMARY KEY,
                            chinese TEXT NOT NULL,
                            category TEXT,
                            source TEXT,
                            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    ''')
                    # 创建索引优化分类查询与中英文大小写检索
                    for idx_sql in (
                        'CREATE INDEX IF NOT EXISTS idx_category ON translations(category)',
                        'CREATE INDEX IF NOT EXISTS idx_english_nocase ON translations(english COLLATE NOCASE)',
                        'CREATE INDEX IF NOT EXISTS idx_chinese_nocase ON translations(chinese COLLATE NOCASE)',
                    ):
                        try:
                            cursor.execute(idx_sql)
                        except sqlite3.OperationalError as idx_err:
                            logging.warning(f"跳过索引创建 ({idx_sql}): {idx_err}")
                    conn.commit()
            except Exception as e:
                logging.error(f"初始化翻译数据库失败: {e}")

    def _insert_if_not_exists(self, english: str, chinese: str, category: str, source: str) -> bool:
        """[内部方法] 插入数据（如果不存在）"""
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT OR IGNORE INTO translations (english, chinese, category, source)
                    VALUES (?, ?, ?, ?)
                ''', (english, chinese, category, source))
                changed = cursor.rowcount > 0
                conn.commit()
                return changed
        except Exception as exc:
            logging.debug(f"插入词典默认条目失败 ({english}): {exc}")
            return False

    def _get_count(self) -> int:
        """获取总行数"""
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT COUNT(*) FROM translations')
                return cursor.fetchone()[0]
        except Exception as exc:
            logging.debug(f"读取词典总行数失败: {exc}")
            return 0

    def get_translation(self, english_text: str, category: Optional[str] = None) -> Optional[str]:
        """
        获取中文翻译
        优先从内存缓存读取，缓存穿透则读库（支持大小写不敏感兜底）并回填
        """
        english_text = english_text.strip()
        if not english_text:
            return None

        # 1. 尝试内存缓存（加锁防止并发读写竞态）
        with self._lock:
            if english_text in self._cache:
                data = self._cache[english_text]
                if not category or data['category'] == category:
                    return data['chinese']

        # 2. 查询数据库
        try:
            with self._lock:
                cursor = self._conn.cursor()
                row = None
                
                # A. 尝试精确匹配（原文 + 分类）
                if category:
                    cursor.execute('SELECT chinese, category FROM translations WHERE english = ? AND category = ?', (english_text, category))
                    row = cursor.fetchone()
                
                # B. 尝试精确匹配（仅原文）
                if not row:
                    cursor.execute('SELECT chinese, category FROM translations WHERE english = ?', (english_text,))
                    row = cursor.fetchone()
                
                # C. 兜底匹配：大小写不敏感检索 (COLLATE NOCASE 命中 idx_english_nocase)
                if not row:
                    if category:
                        cursor.execute(
                            'SELECT chinese, category FROM translations WHERE english = ? COLLATE NOCASE AND category = ?',
                            (english_text, category),
                        )
                        row = cursor.fetchone()
                    if not row:
                        cursor.execute(
                            'SELECT chinese, category FROM translations WHERE english = ? COLLATE NOCASE',
                            (english_text,),
                        )
                        row = cursor.fetchone()
                
                if row:
                    chinese, db_cat = row['chinese'], row['category']
                    self._cache[english_text] = {'chinese': chinese, 'category': db_cat}
                    return chinese
        except Exception as e:
            logging.error(f"查询翻译失败 ({english_text}): {e}")
        
        return None

    def add_translation(self, english: str, chinese: str, category: str = 'other', source: str = 'manual') -> bool:
        """添加或更新翻译条目"""
        english = english.strip()
        chinese = chinese.strip()
        if not english:
            return False

        with self._lock:
            try:
                cursor = self._conn.cursor()
                
                # 如果中文名为空，且条目不存在，则拦截；存在则保留其原中文用于缓存一致性
                existing_chinese = None
                if not chinese:
                    cursor.execute('SELECT chinese FROM translations WHERE english = ?', (english,))
                    existing_row = cursor.fetchone()
                    if not existing_row:
                        return False
                    existing_chinese = existing_row['chinese']
                
                # 执行插入或更新
                cursor.execute('''
                    INSERT INTO translations (english, chinese, category, source)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(english) DO UPDATE SET
                        chinese = CASE WHEN excluded.chinese != '' THEN excluded.chinese ELSE translations.chinese END,
                        category = CASE WHEN excluded.category != '' THEN excluded.category ELSE translations.category END,
                        source = excluded.source,
                        created_at = CURRENT_TIMESTAMP
                ''', (english, chinese, category, source))
                self._conn.commit()
                # 同步更新内存缓存（空中文更新分类时不覆盖已有译文，且控制缓存上限）
                effective_chinese = chinese if chinese else (
                    existing_chinese
                    if existing_chinese is not None
                    else self._cache.get(english, {}).get('chinese', '')
                )
                effective_category = category or self._cache.get(english, {}).get('category', 'other')
                if len(self._cache) >= self._cache_max_size and english not in self._cache:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[english] = {'chinese': effective_chinese, 'category': effective_category}
                return True
            except Exception as e:
                logging.error(f"保存翻译到 SQL 失败: {e}")
                return False

    def update_translation(self, english: str, chinese: str, category: str = 'species'):
        """更新翻译条目（别名）"""
        self.add_translation(english, chinese, category)

    def contains(self, english_text: str, category: Optional[str] = None) -> bool:
        """检查是否存在"""
        return self.get_translation(english_text, category) is not None

    def get_all_terms(self) -> Dict[str, str]:
        """获取所有翻译条目（用于兼容旧界面）"""
        results = {}
        try:
            with self._lock:
                cursor = self._conn.cursor()
                cursor.execute('SELECT english, chinese FROM translations')
                for row in cursor.fetchall():
                    results[row['english']] = row['chinese']
        except Exception as e:
            logging.error(f"拉取全量翻译失败: {e}")
        return results

    def get_terms_by_category(self, category: str) -> Dict[str, str]:
        """按分类拉取"""
        results = {}
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute('SELECT english, chinese FROM translations WHERE category = ?', (category,))
            for eng, chi in cursor.fetchall():
                results[eng] = chi
            conn.close()
        except Exception as e:
            logging.error(f"按类拉取翻译失败: {e}")
        return results

    def search_translations(self, query: str, limit: int = 50) -> List[Dict[str, str]]:
        """
        搜索翻译条目 (模糊匹配)
        返回: [{'english':..., 'chinese':..., 'category':..., 'source':...}, ...]
        """
        results = []
        if not query:
            return results
        
        try:
            with self._lock:
                cursor = self._conn.cursor()
                wildcard = f"%{query}%"
                # 搜索英文、中文或来源
                cursor.execute('''
                    SELECT english, chinese, category, source 
                    FROM translations 
                    WHERE english LIKE ? OR chinese LIKE ? OR source LIKE ?
                    LIMIT ?
                ''', (wildcard, wildcard, wildcard, limit))
                
                for row in cursor.fetchall():
                    results.append({
                        'english': row['english'],
                        'chinese': row['chinese'],
                        'category': row['category'],
                        'source': row['source']
                    })
        except Exception as e:
            logging.error(f"搜索翻译失败: {e}")
        return results

    _NOISE_PATTERNS_RE = re.compile(
        r"\b(phage|bacteriophage|virus|unclassified|complex|subsp\.?|strain|environmental|bacterium|uncultured|endosymbiont)\b"
    )
    _LATIN_GENUS_WORD_RE = re.compile(r"^[A-Za-z]{2,}$")
    _LATIN_EPITHET_WORD_RE = re.compile(r"^[a-z]{2,}$")
    _NON_EPITHET_WORDS = frozenset({
        "sp", "spp", "virus", "phage", "bacterium", "group", "complex", "strain",
    })

    @staticmethod
    def _escape_like(text: str) -> str:
        """转义 SQLite LIKE 通配符"""
        return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _build_chinese_variants(chinese_text: str) -> List[str]:
        """构建中文检索变体（原文及去掉末尾“属”/“种”的变体）"""
        raw = (chinese_text or "").strip()
        if not raw:
            return []
        variants = [raw]
        if len(raw) > 1 and raw[-1] in ("属", "种"):
            stripped = raw[:-1].strip()
            if stripped and stripped not in variants:
                variants.append(stripped)
        return variants

    @classmethod
    def _score_reverse_candidate(
        cls,
        entry: Dict[str, str],
        orig_query: str,
    ) -> Tuple[int, int, int, str]:
        """统一打分函数：精确相等 > 单词拉丁属名 > 标准双名种名 > 其余词条，并大幅降权干扰长尾词条"""
        chinese = (entry.get("chinese") or "").strip()
        english = (entry.get("english") or "").strip()
        match_type = entry.get("match_type", "contains")

        if match_type == "exact":
            score = 1200 if chinese.lower() == orig_query.lower() else 1050
        elif match_type == "prefix":
            score = 600 if chinese.lower().startswith(orig_query.lower()) else 520
        else:
            score = 200

        eng_lower = english.lower()
        noise_hits = len(cls._NOISE_PATTERNS_RE.findall(eng_lower))
        if noise_hits:
            score -= 450 * noise_hits

        words = english.split()
        if len(words) == 1 and cls._LATIN_GENUS_WORD_RE.fullmatch(words[0]) and noise_hits == 0:
            score += 350
        elif (
            len(words) == 2
            and cls._LATIN_GENUS_WORD_RE.fullmatch(words[0])
            and cls._LATIN_EPITHET_WORD_RE.fullmatch(words[1])
            and words[1].lower() not in cls._NON_EPITHET_WORDS
            and noise_hits == 0
        ):
            score += 250
        else:
            score -= 40 * max(0, len(words) - 2)

        return (-score, len(chinese), len(english), english)

    def reverse_lookup(self, chinese_text: str, limit: int = 10) -> List[Dict[str, str]]:
        """
        中文反向检索英文学名：
        支持精准匹配 -> 前缀匹配 -> 包含匹配，并按属名/双名种名优先及去噪规则排序。
        """
        orig_query = (chinese_text or "").strip()
        if not orig_query or limit <= 0 or not getattr(self, "_conn", None):
            return []

        variants = self._build_chinese_variants(orig_query)
        candidates: Dict[str, Dict[str, str]] = {}

        def _collect(sql: str, params: Tuple[Any, ...], match_type: str) -> None:
            cursor.execute(sql, params)
            for row in cursor.fetchall():
                eng = row["english"]
                if eng in candidates:
                    continue
                candidates[eng] = {
                    "english": eng,
                    "chinese": row["chinese"] or "",
                    "category": row["category"] or "",
                    "source": row["source"] or "",
                    "match_type": match_type,
                }

        try:
            with self._lock:
                cursor = self._conn.cursor()
                exact_cap = max(limit * 5, 50)
                prefix_cap = max(limit * 10, 100)
                contains_cap = max(limit * 12, 120)

                for var in variants:
                    _collect(
                        "SELECT english, chinese, category, source FROM translations "
                        "WHERE chinese = ? COLLATE NOCASE LIMIT ?",
                        (var, exact_cap),
                        "exact",
                    )

                for var in variants:
                    escaped = self._escape_like(var)
                    _collect(
                        "SELECT english, chinese, category, source FROM translations "
                        "WHERE chinese LIKE ? ESCAPE '\\' COLLATE NOCASE "
                        "ORDER BY LENGTH(chinese) ASC LIMIT ?",
                        (f"{escaped}%", prefix_cap),
                        "prefix",
                    )

                if len(candidates) < max(limit * 3, 30):
                    for var in variants:
                        escaped = self._escape_like(var)
                        _collect(
                            "SELECT english, chinese, category, source FROM translations "
                            "WHERE chinese LIKE ? ESCAPE '\\' COLLATE NOCASE "
                            "ORDER BY LENGTH(chinese) ASC LIMIT ?",
                            (f"%{escaped}%", contains_cap),
                            "contains",
                        )
        except Exception as exc:
            logging.error(f"反向检索翻译失败 ({orig_query}): {exc}")
            return []

        ranked = sorted(
            candidates.values(),
            key=lambda item: self._score_reverse_candidate(item, orig_query),
        )
        return ranked[:limit]

    @staticmethod
    def _verify_genus_with_taxonomy(genus_latin: str, species_latin: str) -> Tuple[str, bool]:
        """延迟导入 TaxonomyProvider 核实/规范化拉丁属名（离线缺库时优雅降级）"""
        try:
            from ..taxonomy_provider import get_taxonomy_provider

            provider = get_taxonomy_provider()
            if not provider.is_ready:
                return genus_latin, False

            # 优先核实已提取的属名自身，避免旧种异名在 NCBI 中被直接跳转到新属而覆盖原属名
            for query in (genus_latin, species_latin):
                if not query:
                    continue
                lineage = provider.get_lineage_details(query)
                for node in lineage:
                    if node.get("rank") == "genus":
                        verified = extract_latin_genus(node.get("name", ""))
                        if verified:
                            return verified, True
        except Exception as exc:
            logging.debug(f"TaxonomyProvider 核实属名失败 ({genus_latin}/{species_latin}): {exc}")
        return genus_latin, False

    def _resolve_genus_cn_fallback(
        self, genus_latin: str, species_latin: str, species_cn: str
    ) -> Tuple[str, str]:
        """根据规范拉丁属名检索中文属名，并尝试补齐缺失的中文种名"""
        genus_cn = self.get_translation(genus_latin) or ""
        updated_sp_cn = species_cn
        if not updated_sp_cn and species_latin:
            updated_sp_cn = self.get_translation(species_latin) or ""

        if not genus_cn:
            sp_placeholder = self.get_translation(f"{genus_latin} sp.")
            if sp_placeholder and sp_placeholder.strip().endswith("属") and "未分类" not in sp_placeholder:
                genus_cn = sp_placeholder.strip()

        if not genus_cn:
            try:
                from .maintenance.taxonomy_kb import TaxonomyKnowledgeBase

                kb_entry = TaxonomyKnowledgeBase.GENUS_STANDARD_MAP.get(genus_latin)
                if kb_entry:
                    genus_cn = kb_entry[0]
            except Exception as exc:
                logging.debug(f"读取 taxonomy_kb 属名兜底失败 ({genus_latin}): {exc}")

        if not genus_cn and updated_sp_cn:
            if updated_sp_cn.endswith("属") and len(updated_sp_cn) >= 2 and not updated_sp_cn.startswith("未分类"):
                genus_cn = updated_sp_cn

        return genus_cn, updated_sp_cn

    def _resolve_from_chinese_suffix(self, species_cn: str) -> Tuple[str, str]:
        """当完整中文种名未命中词典时，按常见中文属词尾长度抽词匹配词典单词属名或知识库"""
        if not species_cn:
            return "", ""

        probe_candidates: List[str] = []
        if species_cn.endswith("属") and len(species_cn) >= 2:
            probe_candidates.append(species_cn)
        for suf_len in (5, 4, 3, 2):
            if len(species_cn) >= suf_len:
                suf = species_cn[-suf_len:]
                cand_cn = suf if suf.endswith("属") else f"{suf}属"
                if cand_cn not in probe_candidates:
                    probe_candidates.append(cand_cn)

        for cand_cn in probe_candidates:
            for hit in self.reverse_lookup(cand_cn, limit=10):
                if hit.get("match_type") != "exact":
                    continue
                eng_words = (hit.get("english") or "").strip().split()
                if len(eng_words) == 1:
                    cand_genus = extract_latin_genus(eng_words[0])
                    if cand_genus:
                        return cand_genus, hit.get("chinese") or cand_cn

        try:
            from .maintenance.taxonomy_kb import TaxonomyKnowledgeBase

            for suf_len in (5, 4, 3, 2):
                if len(species_cn) < suf_len:
                    continue
                suf = species_cn[-suf_len:]
                for kb_genus, (kb_genus_cn, kb_tail, _errs) in TaxonomyKnowledgeBase.GENUS_STANDARD_MAP.items():
                    if suf == kb_tail or f"{suf}属" == kb_genus_cn:
                        dict_cn = self.get_translation(kb_genus) or kb_genus_cn
                        return kb_genus, dict_cn
        except Exception as exc:
            logging.debug(f"后缀匹配 taxonomy_kb 失败 ({species_cn}): {exc}")

        return "", ""

    def resolve_genus_names(self, species_cn: str = "", species_latin: str = "") -> Dict[str, Any]:
        """
        统一解析物种对应的规范拉丁属名与中文属名。
        严禁按 category='genus' 强过滤（真实词库中大量纯属名标为 'species'）。
        """
        sp_cn = (species_cn or "").strip()
        sp_latin = (species_latin or "").strip()
        genus_latin = extract_latin_genus(sp_latin) if sp_latin else ""
        genus_cn = ""
        taxonomy_verified = False

        if not genus_latin and sp_cn:
            for hit in self.reverse_lookup(sp_cn, limit=15):
                cand_eng = (hit.get("english") or "").strip()
                cand_genus = extract_latin_genus(cand_eng)
                if cand_genus:
                    sp_latin = cand_eng
                    genus_latin = cand_genus
                    break
            if not genus_latin:
                genus_latin, genus_cn = self._resolve_from_chinese_suffix(sp_cn)

        if genus_latin or sp_latin:
            genus_latin, taxonomy_verified = self._verify_genus_with_taxonomy(genus_latin, sp_latin)

        if genus_latin:
            resolved_genus_cn, sp_cn = self._resolve_genus_cn_fallback(genus_latin, sp_latin, sp_cn)
            if resolved_genus_cn:
                genus_cn = resolved_genus_cn

        if not genus_latin:
            source = "unresolved"
        elif genus_cn:
            source = "taxonomy+dictionary" if taxonomy_verified else "dictionary"
        else:
            source = "latin_only"

        return {
            "genus_latin": genus_latin,
            "genus_cn": genus_cn,
            "species_latin": sp_latin,
            "species_cn": sp_cn,
            "source": source,
        }

    def intelligent_repair_categories(self) -> dict:
        """
        智能修复分类：针对标记为 'other' 的条目，利用 TermExtractor 重新判定
        """
        results = {"total": 0, "fixed": 0, "remained": 0}
        from .term_extractor import TermExtractor
        extractor = TermExtractor()
        
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            # 1. 找出所有分类为 'other' 的记录
            cursor.execute("SELECT english, chinese FROM translations WHERE category = 'other'")
            others = cursor.fetchall()
            results["total"] = len(others)
            
            updates = []
            for english, _chinese in others:
                # 重新判定分类
                new_cat = extractor._determine_category(english)
                if new_cat != 'other':
                    updates.append((new_cat, english))
            
            # 2. 批量更新
            if updates:
                cursor.executemany("UPDATE translations SET category = ? WHERE english = ?", updates)
                conn.commit()
                results["fixed"] = len(updates)
                
                # 同步更新内存缓存
                with self._lock:
                    for new_cat, english in updates:
                        if english in self._cache:
                            self._cache[english]['category'] = new_cat
            
            conn.close()
            results["remained"] = results["total"] - results["fixed"]
            
        except Exception as e:
            logging.error(f"智能修复分类失败: {e}")
            
        return results

    def update_translation_entry(self, english: str, new_chinese: str, category: str = 'species') -> bool:
        """
        更新特定条目的中文翻译 (支持新增/覆盖)
        """
        return self.add_translation(english, new_chinese, category=category, source='manual_correction')

    def get_dictionary_stats(self) -> dict:
        """获取词库统计信息"""
        try:
            with self._lock:
                cursor = self._conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM translations")
                total = cursor.fetchone()[0]
                cursor.execute("SELECT COUNT(*) FROM translations WHERE source != 'verified' OR source IS NULL")
                pending = cursor.fetchone()[0]
                return {"total": total, "pending": pending}
        except Exception as e:
            logging.error(f"获取词库统计失败: {e}")
            return {"total": 0, "pending": 0}

    def get_dictionary_page(self, page: int = 1, limit: int = 100, query: Optional[str] = None, category: str = "all", proofread_mode: bool = False) -> dict:
        """分页获取词库数据"""
        try:
            with self._lock:
                cursor = self._conn.cursor()
                conditions = []
                params = []
                if proofread_mode:
                    conditions.append("(source != 'verified' OR source IS NULL)")
                if category != "all":
                    conditions.append("category = ?")
                    params.append(category)
                if query and query.strip():
                    q = f"%{query.strip()}%"
                    conditions.append("(english LIKE ? OR chinese LIKE ?)")
                    params.extend([q, q])
                
                where_clause = ""
                if conditions:
                    where_clause = "WHERE " + " AND ".join(conditions)
                
                count_sql = f"SELECT COUNT(*) FROM translations {where_clause}"
                cursor.execute(count_sql, tuple(params))
                total = cursor.fetchone()[0]
                
                offset = (page - 1) * limit
                select_sql = f"SELECT english, chinese, category, source FROM translations {where_clause} ORDER BY created_at DESC LIMIT ? OFFSET ?"
                select_params = params + [limit, offset]
                cursor.execute(select_sql, tuple(select_params))
                
                terms = [{'english': r['english'], 'chinese': r['chinese'], 'category': r['category'], 'source': r['source']} for r in cursor.fetchall()]
                return {"items": terms, "total": total, "page": page, "limit": limit}
        except Exception as e:
            logging.error(f"分页获取词库数据失败: {e}")
            return {"items": [], "total": 0, "page": page, "limit": limit}

    def get_dictionary_all(self, query: Optional[str] = None, category: str = "all", proofread_mode: bool = False, limit: int = -1) -> list:
        """获取所有词库数据 (可带条件)"""
        try:
            with self._lock:
                cursor = self._conn.cursor()
                conditions = []
                params = []
                if proofread_mode:
                    conditions.append("(source != 'verified' OR source IS NULL)")
                if category != "all":
                    conditions.append("category = ?")
                    params.append(category)
                if query and query.strip():
                    q = f"%{query.strip()}%"
                    conditions.append("(english LIKE ? OR chinese LIKE ?)")
                    params.extend([q, q])
                
                where_clause = ""
                if conditions:
                    where_clause = "WHERE " + " AND ".join(conditions)
                
                if limit == -1 or limit > 1000000:
                    sql = f"SELECT english, chinese, category, source FROM translations {where_clause} ORDER BY created_at DESC"
                    cursor.execute(sql, tuple(params))
                else:
                    sql = f"SELECT english, chinese, category, source FROM translations {where_clause} ORDER BY created_at DESC LIMIT ?"
                    cursor.execute(sql, tuple(params + [limit]))
                
                terms = [{'english': r['english'], 'chinese': r['chinese'], 'category': r['category'], 'source': r['source']} for r in cursor.fetchall()]
                return terms
        except Exception as e:
            logging.error(f"获取全量词库数据失败: {e}")
            return []

    def delete_translation_entry(self, english: str) -> bool:
        """安全删除词条并清理缓存"""
        if not english:
            return False
        try:
            with self._lock:
                cursor = self._conn.cursor()
                cursor.execute('DELETE FROM translations WHERE english = ?', (english,))
                success = cursor.rowcount > 0
                self._conn.commit()
                if english in self._cache:
                    del self._cache[english]
                return success
        except Exception as e:
            logging.error(f"删除词条失败: {e}")
            return False

    def verify_translation_entry(self, english: str) -> bool:
        """验证词条并同步更新缓存"""
        if not english:
            return False
        try:
            with self._lock:
                cursor = self._conn.cursor()
                cursor.execute("UPDATE translations SET source = 'verified' WHERE english = ?", (english,))
                success = cursor.rowcount > 0
                self._conn.commit()
                return success
        except Exception as e:
            logging.error(f"验证词条失败: {e}")
            return False



# 全局单例管理器实例
_global_data_manager = None
_manager_lock = threading.Lock()

def get_translation_data_manager() -> TranslationDataManager:
    """获取翻译数据管理器实例（单例模式）"""
    global _global_data_manager
    with _manager_lock:
        if _global_data_manager is None:
            _global_data_manager = TranslationDataManager()
        return _global_data_manager


def get_loaded_translation_data_manager() -> Optional[TranslationDataManager]:
    """仅返回已初始化的翻译数据管理器实例，不触发懒加载。"""
    with _manager_lock:
        return _global_data_manager
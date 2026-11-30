"use client";

import { useEffect, useState, useRef, type FormEvent } from 'react';
import dynamic from 'next/dynamic';
import {
  businessRequest as api,
  fetchCoverAiAvailability,
  listYansiV2ConversationDrafts,
  uploadBusinessLogo,
  isBusinessApiError,
  type Business,
  type Knowledge,
  type Draft,
  type Publication,
  type BrandApplication,
  type BrandAsset,
  type YansiV2ConversationDraftSummary,
} from '@/lib/eza/businessYansi';
import { useAuth } from '@/context/AuthContext';
import SainaBusinessGate from '@/components/saina/SainaBusinessGate';
import { resolveAuthUserDisplayName } from '@/lib/eza/sainaIdentity';
import { SAINA_PLATFORM_ADMIN_ROUTE } from '@/lib/eza/sainaRoutes';
import SainaAuthAccountMark from '@/components/saina/SainaAuthAccountMark';
import BusinessMediaBlocks from '@/components/mirror-landing/BusinessMediaBlocks';
import { parseBusinessMediaBlocks, type PublicBusinessBlock } from '@/lib/eza/mirror/journey/businessMedia';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { buildProfileAvatarDisplaySrc } from '@/lib/eza/profile/avatarDisplayUrl';
import {
  BUSINESS_FINAL_NAV,
  coerceBusinessNavTab,
  resolveBusinessFinalUx,
} from '@/lib/eza/business/finalUx';
import { fetchBusinessDirectStatus } from '@/lib/eza/businessDirectApi';

const tabs = [
  'Genel Bakış',
  'Bilgi Havuzu',
  'İçerik Kütüphanesi',
  'Yansı Oluştur',
  'Yansılarım',
  'Ayarlar',
] as const;
const LOGIN_MSG = 'Business yönetimi için giriş yapmalısın.';

type CatalogState = 'idle' | 'loading' | 'ready' | 'unavailable' | 'blocked';
type SectionKey = 'knowledge' | 'drafts' | 'assets' | 'members';

function SectionLoading({ label = 'Bölüm yükleniyor…' }: { label?: string }) {
  return (
    <p className="biz-section-lead" data-testid="biz-section-loading" style={{ padding: '12px 0' }}>
      {label}
    </p>
  );
}

const BusinessYansiStudio = dynamic(() => import('@/components/saina/business-studio/BusinessYansiStudio'), {
  ssr: false,
  loading: () => <SectionLoading label="Gelişmiş düzenleyici yükleniyor…" />,
});
const BusinessYansiConversationCreate = dynamic(
  () => import('@/components/saina/business-studio/BusinessYansiConversationCreate'),
  {
    ssr: false,
    loading: () => <SectionLoading label="Yansı Oluştur yükleniyor…" />,
  },
);
const BusinessKnowledgePool = dynamic(() => import('@/components/saina/business-studio/BusinessKnowledgePool'), {
  ssr: false,
  loading: () => <SectionLoading label="Bilgi Havuzu yükleniyor…" />,
});
const BusinessAssetLibrary = dynamic(() => import('@/components/saina/business-studio/BusinessAssetLibrary'), {
  ssr: false,
  loading: () => <SectionLoading label="İçerik Kütüphanesi yükleniyor…" />,
});

function fields(form: HTMLFormElement) {
  return Object.fromEntries(new FormData(form).entries());
}

function statusClass(status: string) {
  return `biz-status biz-status--${status}`;
}

function mediaBlockLabel(type: string) {
  if (type === 'image') return 'Görsel';
  if (type === 'video') return 'Video';
  if (type === 'map') return 'Konum';
  return 'Bağlantı';
}

/** Display-only: strip common markdown emphasis markers without mutating stored content. */
function displayPlainTitle(value: string | null | undefined): string {
  return String(value || '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/__(.+?)__/g, '$1')
    .replace(/`(.+?)`/g, '$1')
    .trim();
}

function BrandMark({
  name,
  logoUrl,
  cacheBust,
  size = 'nav',
  testId,
}: {
  name: string;
  logoUrl?: string | null;
  cacheBust?: string | number | null;
  size?: 'nav' | 'hero';
  testId?: string;
}) {
  const cls = size === 'hero' ? 'biz-overview-logo' : 'biz-brand-mark';
  const src = logoUrl ? buildProfileAvatarDisplaySrc(logoUrl, cacheBust ?? undefined) : '';
  const [imageFailed, setImageFailed] = useState(false);
  const showImage = Boolean(src) && !imageFailed;
  // Reset when the logo locator or cache-bust changes (new upload / reload).
  useEffect(() => {
    setImageFailed(false);
  }, [src]);
  if (showImage) {
    return (
      <div className={cls} aria-hidden data-testid={testId}>
        <img
          key={src}
          src={src}
          alt=""
          onError={() => {
            setImageFailed(true);
          }}
        />
      </div>
    );
  }
  return (
    <div className={cls} aria-hidden data-testid={testId}>
      {(name.trim()[0] || 'B').toUpperCase()}
    </div>
  );
}

export default function SainaBusinessManager() {
  const { isAuthenticated, isAuthReady, user, logout } = useAuth();
  const searchParams = useSearchParams();
  const [items, setItems] = useState<Business[]>([]);
  const [applications, setApplications] = useState<BrandApplication[]>([]);
  const [selected, setSelected] = useState('');
  const [coverAiEnabled, setCoverAiEnabled] = useState(false);
  const [picked, setPicked] = useState(false);
  const [business, setBusiness] = useState<Business | null>(null);
  const [role, setRole] = useState('viewer');
  const [knowledge, setKnowledge] = useState<Knowledge[]>([]);
  const [assets, setAssets] = useState<BrandAsset[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [publications, setPublications] = useState<Publication[]>([]);
  const [overviewStats, setOverviewStats] = useState({
    draftCount: 0,
    publishedCount: 0,
    usableKnowledgeCount: 0,
  });
  const [brandLoading, setBrandLoading] = useState(false);
  const [sectionLoading, setSectionLoading] = useState<Partial<Record<SectionKey, boolean>>>({});
  const [loadedSections, setLoadedSections] = useState<Partial<Record<SectionKey, boolean>>>({});
  const [finalUxBackendReady, setFinalUxBackendReady] = useState(false);
  const selectedBusinessFinalUxEligible = Boolean(
    business?.businessFinalUxEligible ??
      items.find((row) => row.id === selected)?.businessFinalUxEligible
  );
  const finalUx = resolveBusinessFinalUx(
    searchParams?.get('finalUx') ?? null,
    finalUxBackendReady,
    selectedBusinessFinalUxEligible
  );
  const navTabs = (finalUx ? BUSINESS_FINAL_NAV : tabs) as readonly string[];
  const [tab, setTab] = useState<string>('Genel Bakış');
  const [admin, setAdmin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  /** Catalog load is separate from brand membership — never treat API-down as no-access. */
  const [catalogState, setCatalogState] = useState<CatalogState>('idle');
  const [serviceMessage, setServiceMessage] = useState('');
  const [knowledgeUi, setKnowledgeUi] = useState({ formOpen: false, dirty: false });
  const [assetUi, setAssetUi] = useState({ formOpen: false, dirty: false });
  const [logoFile, setLogoFile] = useState<File | null>(null);
  const [logoPreview, setLogoPreview] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<Draft | null>(null);
  const [resumeDraftId, setResumeDraftId] = useState<string | null>(null);
  const [v2Drafts, setV2Drafts] = useState<YansiV2ConversationDraftSummary[]>([]);
  const [v2DraftTotal, setV2DraftTotal] = useState(0);
  const [v2DraftsError, setV2DraftsError] = useState<string | null>(null);
  const [editorialChat, setEditorialChat] = useState('');
  const [answer, setAnswer] = useState('');
  const [previewMedia, setPreviewMedia] = useState<PublicBusinessBlock[]>([]);
  const [engineOpen, setEngineOpen] = useState(false);
  const [members, setMembers] = useState<{ user_id: string; role: string }[]>([]);
  const [menuOpen, setMenuOpen] = useState(false);
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const loadedSectionsRef = useRef(loadedSections);
  loadedSectionsRef.current = loadedSections;
  const roleRef = useRef(role);
  roleRef.current = role;
  const editor = role === 'editor' || role === 'owner';
  const legacyPublicCount = publications.filter((p) => p.visibility === 'public').length;
  const publicCount =
    overviewStats.publishedCount > 0
      ? overviewStats.publishedCount
      : legacyPublicCount + v2Drafts.filter((d) => d.status === 'published').length;
  const draftCount = overviewStats.draftCount;
  const usableKnowledgeCount = overviewStats.usableKnowledgeCount;
  const headerBrand = business || items.find((row) => row.id === selected) || null;

  async function loadList() {
    const data = await api<{ items: Business[]; canProvision: boolean }>();
    setItems(data.items);
    setAdmin(data.canProvision);
    return data;
  }

  async function loadApplications() {
    const data = await api<{ items: BrandApplication[] }>('/applications/mine');
    setApplications(data.items);
    return data.items;
  }

  async function loadOverview(id: string) {
    const overview = await api<{
      business: Business;
      role: string;
      publications: Publication[];
      stats?: {
        draftCount?: number;
        publishedCount?: number;
        usableKnowledgeCount?: number;
      };
    }>(`/${id}/overview`);
    if (selectedRef.current !== id) return null;
    setBusiness(overview.business);
    setRole(overview.role);
    setPublications(overview.publications);
    setOverviewStats({
      draftCount: Number(overview.stats?.draftCount ?? 0),
      publishedCount: Number(overview.stats?.publishedCount ?? 0),
      usableKnowledgeCount: Number(overview.stats?.usableKnowledgeCount ?? 0),
    });
    return overview;
  }

  async function loadSection(id: string, section: SectionKey, { force = false }: { force?: boolean } = {}) {
    if (!force && loadedSectionsRef.current[section]) return;
    setSectionLoading((prev) => ({ ...prev, [section]: true }));
    try {
      if (section === 'knowledge') {
        const kb = await api<{ items: Knowledge[] }>(`/${id}/knowledge`);
        if (selectedRef.current !== id) return;
        setKnowledge(kb.items);
      } else if (section === 'drafts') {
        const studio = await api<{ items: Draft[] }>(`/${id}/drafts`);
        if (selectedRef.current !== id) return;
        setDrafts(studio.items);

        let v2Items: YansiV2ConversationDraftSummary[] = [];
        let v2Total = 0;
        let v2Error: string | null = null;
        try {
          const v2List = await listYansiV2ConversationDrafts(id, { limit: 50, offset: 0 });
          v2Items = v2List.items || [];
          v2Total = Number(v2List.total ?? v2Items.length);
        } catch (err) {
          v2Error =
            err instanceof Error && err.message
              ? err.message
              : 'Sohbet taslakları yüklenemedi.';
          v2Items = [];
          v2Total = 0;
        }
        if (selectedRef.current !== id) return;
        setV2Drafts(v2Items);
        setV2DraftTotal(v2Total);
        setV2DraftsError(v2Error);
        setOverviewStats((prev) => ({
          ...prev,
          draftCount:
            studio.items.filter((d) => d.status !== 'published').length +
            v2Items.filter((d) => d.status !== 'published' && d.status !== 'archived').length,
        }));
      } else if (section === 'assets') {
        const library = await api<{ items: BrandAsset[] }>(`/${id}/assets`);
        if (selectedRef.current !== id) return;
        setAssets(library.items);
      } else if (section === 'members') {
        if (roleRef.current !== 'owner') {
          if (selectedRef.current !== id) return;
          setMembers([]);
        } else {
          const memberRows = (await api<{ items: { user_id: string; role: string }[] }>(`/${id}/members`)).items;
          if (selectedRef.current !== id) return;
          setMembers(memberRows);
        }
      }
      if (selectedRef.current !== id) return;
      setLoadedSections((prev) => ({ ...prev, [section]: true }));
    } finally {
      if (selectedRef.current === id) {
        setSectionLoading((prev) => ({ ...prev, [section]: false }));
      }
    }
  }

  /** Mutations refresh overview plus any sections already opened in this brand session. */
  async function load(id: string) {
    await loadOverview(id);
    if (selectedRef.current !== id) return;
    const opened = loadedSectionsRef.current;
    const jobs: Promise<void>[] = [];
    if (opened.knowledge) jobs.push(loadSection(id, 'knowledge', { force: true }));
    if (opened.drafts) jobs.push(loadSection(id, 'drafts', { force: true }));
    if (opened.assets) jobs.push(loadSection(id, 'assets', { force: true }));
    if (opened.members) jobs.push(loadSection(id, 'members', { force: true }));
    if (jobs.length) await Promise.all(jobs);
  }

  useEffect(() => {
    let active = true;
    fetchBusinessDirectStatus()
      .then((status) => {
        if (!active) return;
        // Prefer explicit finalUxBackendReady; older/local status payloads may omit it
        // while still advertising localFixtureOverrideAuthorized.
        const ready =
          typeof status.finalUxBackendReady === 'boolean'
            ? status.finalUxBackendReady
            : Boolean(status.localFixtureOverrideAuthorized);
        setFinalUxBackendReady(ready);
      })
      .catch(() => {
        if (active) setFinalUxBackendReady(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // When backend readiness or tenant eligibility flips async, keep `tab` inside navTabs
  // so the workspace never points at a removed / blank section.
  useEffect(() => {
    const next = coerceBusinessNavTab(tab, finalUx);
    if (next !== tab) setTab(next);
  }, [finalUx, tab]);

  useEffect(() => {
    if (!isAuthReady) return;
    let active = true;
    if (!isAuthenticated) {
      setItems([]);
      setApplications([]);
      setSelected('');
      setPicked(false);
      setBusiness(null);
      setError('');
      setAdmin(false);
      setCatalogState('idle');
      setServiceMessage('');
      return;
    }
    setError('');
    setServiceMessage('');
    setCatalogState('loading');
    Promise.all([loadList(), loadApplications()])
      .then(([list]) => {
        if (!active) return;
        setCatalogState('ready');
        const rows = list.items;
        setAdmin(Boolean(list.canProvision));
        const requested = searchParams?.get('business') || '';
        if (requested && rows.some((row) => row.id === requested)) {
          setSelected(requested);
          setPicked(true);
          return;
        }
        if (rows.length === 1) {
          setSelected(rows[0].id);
          setPicked(true);
        } else {
          setSelected('');
          setPicked(false);
        }
      })
      .catch((e) => {
        if (!active) return;
        // Keep BiligN session; classify Business API failure separately from brand access.
        setItems([]);
        setApplications([]);
        setSelected('');
        setPicked(false);
        setAdmin(false);
        if (isBusinessApiError(e) && e.kind === 'unavailable') {
          setCatalogState('unavailable');
          setServiceMessage(e.message);
          setError('');
          return;
        }
        setCatalogState('blocked');
        setServiceMessage(isBusinessApiError(e) ? e.message : e instanceof Error ? e.message : 'İşlem tamamlanamadı.');
        setError(isBusinessApiError(e) ? e.message : e instanceof Error ? e.message : 'İşlem tamamlanamadı.');
      });
    return () => {
      active = false;
    };
  }, [isAuthReady, isAuthenticated, user?.user_id]);

  useEffect(() => {
    // Clear previous tenant data immediately so brand switches never flash foreign content.
    setBusiness(null);
    setKnowledge([]);
    setAssets([]);
    setDrafts([]);
    setPublications([]);
    setMembers([]);
    setOverviewStats({ draftCount: 0, publishedCount: 0, usableKnowledgeCount: 0 });
    setLoadedSections({});
    setSectionLoading({});
    setCoverAiEnabled(false);
    setResumeDraftId(null);
    setV2Drafts([]);
    setV2DraftTotal(0);
    setV2DraftsError(null);
    setAnswer('');
    setPreviewMedia([]);
    setEditorialChat('');
    setKnowledgeUi({ formOpen: false, dirty: false });
    setAssetUi({ formOpen: false, dirty: false });
    setLogoFile(null);
    setLogoPreview(null);
    setEditDraft(null);
    setTab(coerceBusinessNavTab(finalUx ? 'Yansılarım' : 'Genel Bakış', finalUx));
    if (!selected) {
      setBrandLoading(false);
      return;
    }
    let active = true;
    setBrandLoading(true);
    loadOverview(selected)
      .catch((e) => {
        if (active) setError(e instanceof Error ? e.message : 'İşlem tamamlanamadı.');
      })
      .finally(() => {
        if (active) setBrandLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selected]);

  useEffect(() => {
    if (!selected || !business) return;
    const fail = (e: unknown) => setError(e instanceof Error ? e.message : 'İşlem tamamlanamadı.');
    if (tab === 'Bilgi Havuzu') {
      void loadSection(selected, 'knowledge').catch(fail);
    } else if (tab === 'İçerik Kütüphanesi') {
      void Promise.all([loadSection(selected, 'assets'), loadSection(selected, 'knowledge')]).catch(fail);
    } else if (tab === 'Yansı Oluştur') {
      void Promise.all([
        loadSection(selected, 'knowledge'),
        loadSection(selected, 'assets'),
      ]).catch(fail);
    } else if (tab === 'Yansılarım') {
      void Promise.all([
        loadSection(selected, 'drafts'),
        loadSection(selected, 'knowledge'),
        loadSection(selected, 'assets'),
      ]).catch(fail);
    } else if (tab === 'Ayarlar' && role === 'owner') {
      void loadSection(selected, 'members').catch(fail);
    }
  }, [selected, business, tab, role]);

  useEffect(() => {
    if (!selected || (tab !== 'Yansı Oluştur' && tab !== 'Yansılarım')) {
      if (tab !== 'Yansı Oluştur' && tab !== 'Yansılarım') setCoverAiEnabled(false);
      return;
    }
    let active = true;
    fetchCoverAiAvailability(selected)
      .then((enabled) => {
        if (active) setCoverAiEnabled(enabled);
      })
      .catch(() => {
        if (active) setCoverAiEnabled(false);
      });
    return () => {
      active = false;
    };
  }, [selected, tab]);

  function goToTab(next: string) {
    if (tab === 'Bilgi Havuzu' && knowledgeUi.formOpen && knowledgeUi.dirty && next !== 'Bilgi Havuzu') {
      if (!window.confirm('Kaydedilmemiş değişiklikler var. Çıkmak istiyor musunuz?')) return;
      setKnowledgeUi({ formOpen: false, dirty: false });
    }
    if (tab === 'İçerik Kütüphanesi' && assetUi.formOpen && assetUi.dirty && next !== 'İçerik Kütüphanesi') {
      if (!window.confirm('Kaydedilmemiş değişiklikler var. Çıkmak istiyor musunuz?')) return;
      setAssetUi({ formOpen: false, dirty: false });
    }
    setTab(next);
  }

  async function run(action: () => Promise<unknown>) {
    if (busy) throw new Error('İşlem devam ediyor.');
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await action();
      if (selected) await load(selected);
      await loadList();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'İşlem tamamlanamadı.');
      throw e;
    } finally {
      setBusy(false);
    }
  }

  function submit(action: (data: Record<string, FormDataEntryValue>) => Promise<unknown>) {
    return (e: FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      const data = fields(e.currentTarget);
      void run(() => action(data));
    };
  }

  const base = `/${selected}`;

  async function transition(kind: 'knowledge' | 'drafts', row: Knowledge | Draft, target: string) {
    await api(`${base}/${kind}/${row.id}/transition`, 'POST', { target, revision: row.revision });
  }

  function draftActions(row: Draft) {
    return (
      <div className="biz-actions">
        {editor && row.status === 'draft' && (
          <button type="button" onClick={() => void run(() => transition('drafts', row, 'review'))}>
            İncelemeye gönder
          </button>
        )}
        {editor && row.status === 'review' && (
          <button type="button" onClick={() => void run(() => transition('drafts', row, 'draft'))}>
            Taslağa geri al
          </button>
        )}
        {role === 'owner' && row.status === 'review' && (
          <button type="button" onClick={() => void run(() => transition('drafts', row, 'approved'))}>
            Onayla
          </button>
        )}
      </div>
    );
  }

  if (!isAuthReady) {
    return (
      <main className="biz-panel">
        <p className="biz-section-lead" style={{ padding: 24 }}>
          Oturum kontrol ediliyor…
        </p>
      </main>
    );
  }

  if (!isAuthenticated) {
    return (
      <main className="biz-panel">
        <SainaBusinessGate mode="anonymous" />
      </main>
    );
  }

  const displayName = resolveAuthUserDisplayName(user);
  const accountMenu = (
    <div className="biz-account-menu">
      <button
        type="button"
        className="biz-account-trigger"
        aria-expanded={menuOpen}
        aria-haspopup="menu"
        onClick={() => setMenuOpen((v) => !v)}
      >
        <SainaAuthAccountMark user={user} />
        <span className="biz-account-name" data-testid="biz-account-name">
          {displayName}
        </span>
      </button>
      {menuOpen ? (
        <div className="biz-account-dropdown" role="menu">
          <p className="biz-account-email">{user?.email}</p>
          {admin ? (
            <Link
              role="menuitem"
              href={SAINA_PLATFORM_ADMIN_ROUTE}
              className="biz-account-item"
              onClick={() => setMenuOpen(false)}
            >
              Platform Yönetimi
            </Link>
          ) : null}
          <Link
            role="menuitem"
            href="/standalone/discover"
            className="biz-account-item"
            onClick={() => setMenuOpen(false)}
          >
            BiligN&apos;e geç
          </Link>
          <button
            type="button"
            role="menuitem"
            className="biz-account-item"
            onClick={() => {
              setMenuOpen(false);
              logout();
            }}
          >
            Çıkış yap
          </button>
        </div>
      ) : null}
    </div>
  );

  if (catalogState === 'loading') {
    return (
      <main className="biz-panel">
        <SainaBusinessGate mode="loading" />
      </main>
    );
  }

  if (catalogState === 'unavailable' || catalogState === 'blocked') {
    return (
      <main className="biz-panel">
        <SainaBusinessGate
          mode="unavailable"
          serviceMessage={serviceMessage || 'BiligN Business şu anda kullanıma hazırlanıyor.'}
          serviceNote={
            catalogState === 'unavailable'
              ? 'Oturumun açık. Business kullanıma açıldığında aynı BiligN hesabınla devam edebilirsin.'
              : 'BiligN oturumun korunuyor. Marka başvurusu yalnızca Business servisi yanıt verdiğinde açılır.'
          }
        />
      </main>
    );
  }

  if (catalogState !== 'ready') {
    return (
      <main className="biz-panel">
        <SainaBusinessGate mode="loading" />
      </main>
    );
  }

  // Platform admin capability must not replace Business membership. Admins without a brand
  // stay on Business onboarding (application form), same as non-admins.
  if (!picked && items.length > 1) {
    return (
      <main className="biz-panel">
        <SainaBusinessGate
          mode="pick"
          businesses={items}
          busy={busy}
          error={error}
          onSelectBusiness={(id) => {
            setSelected(id);
            setPicked(true);
          }}
        />
      </main>
    );
  }

  // Application form only after a successful Business catalog response with no memberships.
  if (!items.length) {
    return (
      <main className="biz-panel">
        <SainaBusinessGate
          mode="no-access"
          applications={applications}
          busy={busy}
          error={error === LOGIN_MSG ? '' : error}
          notice={notice}
          onSubmitApplication={async (payload) => {
            await run(async () => {
              await api('/applications', 'POST', payload);
              await loadApplications();
              setNotice('Başvurunuz alındı. Onay sonrası Business hesabınız açılır.');
            });
          }}
        />
      </main>
    );
  }

  return (
    <main className="biz-panel">
      <header className="biz-panel-header">
        <div className="biz-brand-block">
          <BrandMark
            name={headerBrand?.name || 'Business'}
            logoUrl={headerBrand?.logo_url}
            cacheBust={headerBrand?.updated_at}
            testId="biz-panel-brand"
          />
          <div className="biz-brand-copy">
            <p className="biz-brand-kicker">Business Yansı</p>
            <p className="biz-brand-title" data-testid="biz-panel-brand-name">
              {headerBrand?.name || 'Yönetim'}
            </p>
          </div>
        </div>
        <div className="biz-header-actions">
          {items.length > 1 ? (
            <>
              <label className="biz-account-label">
                Business hesabı
                <select
                  aria-label="Business hesabı"
                  value={selected}
                  onChange={(e) => setSelected(e.target.value)}
                  disabled={busy}
                >
                  {items.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                className="biz-gate-secondary"
                disabled={busy}
                onClick={() => {
                  setPicked(false);
                  setSelected('');
                  setBusiness(null);
                  setKnowledge([]);
                  setAssets([]);
                  setDrafts([]);
                  setPublications([]);
                  setMembers([]);
                  setOverviewStats({ draftCount: 0, publishedCount: 0, usableKnowledgeCount: 0 });
                  setLoadedSections({});
                  setSectionLoading({});
                  setCoverAiEnabled(false);
                  setError('');
                  setNotice('');
                }}
              >
                Markalar
              </button>
            </>
          ) : null}
          {admin ? (
            <Link className="biz-gate-secondary" href={SAINA_PLATFORM_ADMIN_ROUTE}>
              Platform Yönetimi
            </Link>
          ) : null}
          {accountMenu}
        </div>
      </header>

      {error && (
        <p className="biz-alert" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="biz-notice" role="status">
          {notice}
        </p>
      )}

      <fieldset disabled={busy}>
        {selected ? (
          <div className="biz-body">
            <nav className="biz-nav" aria-label="Business bölümleri" data-final-ux={finalUx ? 'true' : 'false'}>
              {navTabs.map((t) => (
                <button
                  key={t}
                  type="button"
                  className="biz-nav-btn"
                  data-testid={`biz-nav-${t.toLocaleLowerCase('tr').replace(/\s+/g, '-')}`}
                  aria-current={t === tab ? 'page' : undefined}
                  onClick={() => goToTab(t)}
                  disabled={!business && brandLoading}
                >
                  {t}
                </button>
              ))}
            </nav>

            <div className="biz-work">
              {!business ? (
                <SectionLoading label={brandLoading ? 'Marka paneli hazırlanıyor…' : 'Marka bilgisi yükleniyor…'} />
              ) : null}
              {business && tab === 'Genel Bakış' && (
                <section>
                  <h1 className="biz-section-title">Genel Bakış</h1>
                  <p className="biz-section-lead">Doğrulanmış marka bilgileri ve editoryal yayınlar</p>
                  <article className="biz-card">
                    <div className="biz-overview-hero">
                      <BrandMark
                        name={business.name}
                        logoUrl={business.logo_url}
                        cacheBust={business.updated_at}
                        size="hero"
                        testId="biz-overview-brand-logo"
                      />
                      <div>
                        <h2>{business.name}</h2>
                        <p className="biz-overview-desc">{business.description || 'Açıklama henüz eklenmedi.'}</p>
                        <div className="biz-meta-row">
                          <span className={`biz-chip${business.verified || business.official ? ' biz-chip--gold' : ''}`}>
                            {business.official
                              ? 'Resmî Business'
                              : business.verified
                                ? 'Doğrulanmış Business'
                                : 'Doğrulama bekliyor'}
                          </span>
                          <span className="biz-chip">{business.status}</span>
                          <span className="biz-chip">{role}</span>
                        </div>
                      </div>
                    </div>
                    <div className="biz-stats">
                      <div className="biz-stat">
                        <span className="biz-stat-value">{publicCount}</span>
                        <span className="biz-stat-label">Yayımlanmış Yansı</span>
                      </div>
                      <div className="biz-stat">
                        <span className="biz-stat-value">{draftCount}</span>
                        <span className="biz-stat-label">Taslak / inceleme</span>
                      </div>
                      <div className="biz-stat">
                        <span className="biz-stat-value">{usableKnowledgeCount}</span>
                        <span className="biz-stat-label">Havuz kaydı</span>
                      </div>
                    </div>
                    <p className="biz-section-lead" style={{ marginTop: 16, marginBottom: 0 }}>
                      Müşteri sohbetleri bu yönetim alanında paylaşılmaz.
                    </p>
                  </article>
                </section>
              )}

              {business && tab === 'Bilgi Havuzu' && (
                sectionLoading.knowledge && !loadedSections.knowledge ? (
                  <SectionLoading label="Bilgi Havuzu yükleniyor…" />
                ) : (
                <>
                <BusinessKnowledgePool
                  knowledge={knowledge}
                  canEdit={editor}
                  busy={busy}
                  onUiStateChange={setKnowledgeUi}
                  onSave={async (payload) => {
                    await run(async () => {
                      await api(`${base}/knowledge`, 'POST', {
                        title: payload.title,
                        category: payload.category,
                        content: payload.content,
                        source: payload.source,
                        publicAllowed: payload.publicAllowed,
                        ...(payload.itemId ? { itemId: payload.itemId } : {}),
                      });
                      setNotice(payload.itemId ? 'Bilgi güncellendi.' : 'Bilgi kaydedildi.');
                    });
                  }}
                  onDelete={async (row) => {
                    await run(async () => {
                      await api(`${base}/knowledge/${row.id}`, 'DELETE', { revision: row.revision });
                      setNotice('Bilgi silindi.');
                    });
                  }}
                />
                  {editor && (
                    <div className="biz-engine-panel" data-testid="biz-engine-panel">
                      <button
                        type="button"
                        className="biz-engine-toggle"
                        aria-expanded={engineOpen}
                        data-testid="biz-engine-toggle"
                        onClick={() => setEngineOpen((open) => !open)}
                      >
                        <span>Bilgi motorunu test et</span>
                        <span className="biz-engine-toggle-hint" aria-hidden>
                          {engineOpen ? '−' : '+'}
                        </span>
                      </button>
                      {engineOpen ? (
                        <form
                          className="biz-form biz-engine-form"
                          data-testid="biz-engine-form"
                          onSubmit={submit(async (data) => {
                            const result = await api<{ assistant_answer: string; business_media?: unknown }>(`${base}/preview-answer`, 'POST', {
                              question: data.question,
                            });
                            setAnswer(result.assistant_answer);
                            setPreviewMedia(parseBusinessMediaBlocks(result.business_media));
                          })}
                        >
                          <p className="biz-section-lead" style={{ marginBottom: 0 }}>
                            Bu önizleme ziyaretçi mesaj hakkını harcamaz. Yansı oluşturma akışından bağımsızdır.
                          </p>
                          <input name="question" placeholder="Sorun" required />
                          <button type="submit">Cevabı önizle</button>
                          {answer && <p className="biz-copy">{answer}</p>}
                          {previewMedia.length ? <BusinessMediaBlocks blocks={previewMedia} layout="desktop" /> : null}
                        </form>
                      ) : null}
                    </div>
                  )}
                </>
                )
              )}

              {business && tab === 'İçerik Kütüphanesi' && (
                sectionLoading.assets && !loadedSections.assets ? (
                  <SectionLoading label="İçerik Kütüphanesi yükleniyor…" />
                ) : (
                <BusinessAssetLibrary
                  businessId={selected}
                  assets={assets}
                  knowledge={knowledge}
                  canEdit={editor}
                  busy={busy}
                  onUiStateChange={setAssetUi}
                  onChanged={async () => {
                    if (selected) await load(selected);
                  }}
                />
                )
              )}

              {business && tab === 'Yansı Oluştur' && (
                (sectionLoading.knowledge && !loadedSections.knowledge) ||
                (sectionLoading.assets && !loadedSections.assets) ? (
                  <SectionLoading label="Yansı Oluştur yükleniyor…" />
                ) : (
                <section className="biz-yansi-workspace" data-testid="biz-yansi-workspace">
                  <BusinessYansiConversationCreate
                    businessId={selected}
                    assets={assets}
                    knowledge={knowledge}
                    role={role}
                    canEdit={editor}
                    busy={busy}
                    brandName={business.name}
                    startOpen
                    coverAiEnabled={coverAiEnabled}
                    finalUx={finalUx}
                    resumeDraftId={resumeDraftId}
                    onResumeConsumed={() => setResumeDraftId(null)}
                    onConversationDraftIndexed={() => {
                      if (selected) void loadSection(selected, 'drafts', { force: true });
                    }}
                    onOpenLibrary={finalUx ? undefined : () => goToTab('İçerik Kütüphanesi')}
                    onOpenKnowledgePool={finalUx ? undefined : () => goToTab('Bilgi Havuzu')}
                    onSaveKnowledge={async (payload) => {
                      await api(`${base}/knowledge`, 'POST', {
                        title: payload.title,
                        category: payload.category,
                        content: payload.content,
                        source: payload.source,
                        publicAllowed: payload.publicAllowed,
                      });
                    }}
                    onKnowledgeChanged={async () => {
                      if (selected) await loadSection(selected, 'knowledge', { force: true });
                    }}
                    onAssetsChanged={async () => {
                      if (selected) await loadSection(selected, 'assets', { force: true });
                    }}
                    onPublished={(published) => {
                      const hasCover = Boolean(
                        published?.public?.cover &&
                          typeof published.public.cover === 'object' &&
                          (published.public.cover as { assetId?: string }).assetId,
                      );
                      setNotice(
                        hasCover
                          ? 'Yansı yayımlandı. Public bağlantı hazır; kapaklı yayınlar Keşfet uygunluğuna göre listelenebilir.'
                          : 'Yansı yayımlandı. Public bağlantı hazır. Kapak olmadığı için Keşfet’te görünmeyebilir.',
                      );
                      if (selected) void load(selected);
                    }}
                    onImagePublished={() => {
                      setNotice(
                        'Görsel Yansı yayımlandı. Public bağlantı hazır; Keşfet uygunluğuna göre listelenebilir.',
                      );
                      if (selected) void load(selected);
                    }}
                    onOpenMine={() => {
                      setTab('Yansılarım');
                    }}
                  />
                </section>
              )
              )}

              {business && tab === 'Yansılarım' && (
                sectionLoading.drafts && !loadedSections.drafts ? (
                  <SectionLoading label="Yansılarım yükleniyor…" />
                ) : (
                <section className="biz-yansi-mine" data-testid="biz-yansi-mine">
                  <h2 className="biz-section-title">Yansılarım</h2>
                  <p className="biz-section-lead">
                    Taslaklar, inceleme, onay ve yayınlar. İnceleme ve yayın owner onayını atlamaz.
                  </p>
                  <div className="biz-stats" style={{ marginBottom: 16 }}>
                    <div className="biz-stat">
                      <span className="biz-stat-value">{publicCount}</span>
                      <span className="biz-stat-label">Yayında</span>
                    </div>
                    <div className="biz-stat">
                      <span className="biz-stat-value">{draftCount}</span>
                      <span className="biz-stat-label">Taslak / inceleme</span>
                    </div>
                  </div>

                  {v2DraftsError ? (
                    <div className="biz-notice" role="alert" data-testid="biz-v2-drafts-error">
                      <p className="biz-copy">Sohbet taslakları yüklenemedi. {v2DraftsError}</p>
                      <div className="biz-actions">
                        <button
                          type="button"
                          className="biz-btn-primary"
                          data-testid="biz-v2-drafts-retry"
                          onClick={() => {
                            if (!selected) return;
                            void loadSection(selected, 'drafts', { force: true }).catch((e) =>
                              setError(e instanceof Error ? e.message : 'Yeniden yükleme başarısız.'),
                            );
                          }}
                        >
                          Tekrar dene
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {(
                    [
                      ['draft', 'Taslaklar'],
                      ['review', 'İncelemede'],
                      ['approved', 'Onaylananlar'],
                    ] as const
                  ).map(([statusKey, heading]) => {
                    const v1Rows = drafts.filter((d) => d.status === statusKey);
                    const v2Rows = v2Drafts.filter((d) => d.status === statusKey);
                    const empty = !v1Rows.length && !v2Rows.length;
                    return (
                      <div key={statusKey} className="biz-yansi-mine-group" data-testid={`biz-yansi-mine-${statusKey}`}>
                        <h3 className="biz-studio-panel-title">{heading}</h3>
                        {empty ? <p className="biz-empty">Kayıt yok.</p> : null}
                        {v2Rows.map((row) => (
                          <article className="biz-card" key={`v2-${row.id}`} data-testid={`biz-v2-draft-${row.id}`}>
                            <div className="biz-card-head">
                              <h3>{displayPlainTitle(row.title)}</h3>
                              <span className={statusClass(row.status)}>{row.status}</span>
                            </div>
                            <p className="biz-card-meta">
                              revision {row.revision}
                              {row.turnCount ? ` · ${row.turnCount} soru` : ''}
                              {row.updatedAt ? ` · ${row.updatedAt.slice(0, 10)}` : ''}
                            </p>
                            {row.coverAssetId ? (
                              <p className="biz-card-meta">
                                Kapak:{' '}
                                {assets.find((asset) => asset.id === row.coverAssetId)?.title || 'Marka görseli'}
                              </p>
                            ) : null}
                            {editor ? (
                              <div className="biz-actions">
                                <button
                                  type="button"
                                  className="biz-btn-primary"
                                  data-testid={`biz-draft-resume-v2-${row.id}`}
                                  onClick={() => {
                                    setResumeDraftId(row.id);
                                    goToTab('Yansı Oluştur');
                                  }}
                                >
                                  {statusKey === 'approved' ? 'İncele / yayınla' : 'Düzenlemeye devam et'}
                                </button>
                              </div>
                            ) : null}
                          </article>
                        ))}
                        {v1Rows.map((d) => (
                          <article className="biz-card" key={`v1-${d.id}`}>
                            <div className="biz-card-head">
                              <h3>{displayPlainTitle(d.title)}</h3>
                              <span className={statusClass(d.status)}>{d.status}</span>
                            </div>
                            <p className="biz-card-meta">revision {d.revision}</p>
                            {d.media_plan?.coverAssetId ? (
                              <p className="biz-card-meta" data-testid="biz-draft-cover">
                                Kapak:{' '}
                                {(() => {
                                  const cover = assets.find((asset) => asset.id === d.media_plan?.coverAssetId);
                                  if (!cover) return 'Marka görseli';
                                  return `${cover.title} · ${cover.asset_type === 'video' ? 'video' : 'görsel'}`;
                                })()}
                              </p>
                            ) : null}
                            <details>
                              <summary>Soru-cevap önizlemesi</summary>
                              {d.steps.map((s, i) => (
                                <div key={i}>
                                  <strong>
                                    {i + 1}. {displayPlainTitle(s.question)}
                                  </strong>
                                  <p className="biz-copy">{s.answer}</p>
                                  {(d.media_plan?.blocks?.[i] || []).map((block) => (
                                    <p className="biz-card-meta" key={block.assetId}>
                                      {mediaBlockLabel(block.type)}:{' '}
                                      {assets.find((asset) => asset.id === block.assetId)?.title || 'Marka içeriği'}
                                    </p>
                                  ))}
                                </div>
                              ))}
                            </details>
                            {editor && d.status === 'draft' && !d.conversation_id && (
                              <div className="biz-actions">
                                <button
                                  type="button"
                                  data-testid={`biz-draft-edit-${d.id}`}
                                  onClick={() => {
                                    setEditDraft(d);
                                  }}
                                >
                                  Taslağı düzenle
                                </button>
                              </div>
                            )}
                            {draftActions(d)}
                            {editor && d.status === 'approved' && (
                              <div className="biz-actions">
                                <button
                                  type="button"
                                  onClick={() =>
                                    void run(async () => {
                                      const result = await api<{ clientConversationId: string }>(
                                        `${base}/drafts/${d.id}/editorial-conversation`,
                                        'POST'
                                      );
                                      setEditorialChat(result.clientConversationId);
                                      setNotice(
                                        'Editoryal sohbet hazır. Sohbet arşivinden açıp özel Yansı oluşturabilirsiniz.'
                                      );
                                    })
                                  }
                                >
                                  Ayna akışına hazırla
                                </button>
                              </div>
                            )}
                            {role === 'owner' && d.status === 'approved' && (
                              <form
                                className="biz-form"
                                onSubmit={submit((data) =>
                                  api(`${base}/drafts/${d.id}/publish`, 'POST', {
                                    slug: data.slug,
                                    revision: d.revision,
                                  })
                                )}
                              >
                                <input name="slug" placeholder="Yayın adresi (slug)" required />
                                <button type="submit" className="biz-btn-primary">
                                  Onaylı Yansı&apos;yı yayımla
                                </button>
                              </form>
                            )}
                          </article>
                        ))}
                      </div>
                    );
                  })}

                  {v2DraftTotal > v2Drafts.length ? (
                    <div className="biz-actions">
                      <button
                        type="button"
                        className="biz-btn-ghost"
                        data-testid="biz-v2-drafts-more"
                        onClick={() =>
                          void run(async () => {
                            if (!selected) return;
                            const more = await listYansiV2ConversationDrafts(selected, {
                              limit: 50,
                              offset: v2Drafts.length,
                            });
                            setV2Drafts((prev) => [...prev, ...more.items]);
                            setV2DraftTotal(more.total);
                          })
                        }
                      >
                        Daha fazla taslak ({v2Drafts.length}/{v2DraftTotal})
                      </button>
                    </div>
                  ) : null}

                  {editDraft ? (
                    <div className="biz-yansi-workspace-block" data-testid="biz-yansi-v1-editor">
                      <h3 className="biz-studio-panel-title">Taslak düzenleyici</h3>
                      <BusinessYansiStudio
                        key={editDraft.id}
                        businessId={selected}
                        knowledge={knowledge}
                        canEdit={editor}
                        editDraft={editDraft}
                        onClearEdit={() => setEditDraft(null)}
                        brand={{
                          name: business.name,
                          logoUrl: business.logo_url,
                          cacheBust: business.updated_at,
                          verified: business.verified,
                          official: business.official,
                        }}
                        assets={assets}
                        coverAiEnabled={coverAiEnabled}
                        onOpenKnowledgePool={() => goToTab('Bilgi Havuzu')}
                        onDraftSaved={async () => {
                          setEditDraft(null);
                          if (selected) await load(selected);
                          setNotice('Taslak kaydedildi. İncelemeye gönderme owner onayını atlamaz.');
                        }}
                      />
                    </div>
                  ) : null}

                  {editorialChat && (
                    <p>
                      <a href={`/standalone?chat=${encodeURIComponent(editorialChat)}`}>
                        Ayna için editoryal sohbeti aç
                      </a>
                    </p>
                  )}

                  <h3 className="biz-studio-panel-title" style={{ marginTop: 28 }}>
                    Yayınlananlar
                  </h3>
                  {!publications.length &&
                  !v2Drafts.some((row) => row.status === 'published') ? (
                    <p className="biz-empty">Henüz yayımlanmış Yansı yok.</p>
                  ) : null}
                  {v2Drafts
                    .filter((row) => row.status === 'published')
                    .map((row) => (
                      <article className="biz-card" key={`v2-pub-${row.id}`} data-testid={`biz-v2-draft-${row.id}`}>
                        <div className="biz-card-head">
                          <h3>{displayPlainTitle(row.title)}</h3>
                          <span className={statusClass(row.status)}>{row.status}</span>
                        </div>
                        <p className="biz-card-meta">
                          revision {row.revision}
                          {row.publishedVersion != null ? ` · sürüm ${row.publishedVersion}` : ''}
                        </p>
                        {editor ? (
                          <div className="biz-actions">
                            <button
                              type="button"
                              className="biz-btn-ghost"
                              data-testid={`biz-draft-resume-v2-${row.id}`}
                              onClick={() => {
                                setResumeDraftId(row.id);
                                goToTab('Yansı Oluştur');
                              }}
                            >
                              Görüntüle
                            </button>
                          </div>
                        ) : null}
                      </article>
                    ))}
                  {publications.map((p) => (
                    <article className="biz-card" key={p.slug + ':' + p.journey_version}>
                      <div className="biz-card-head">
                        <h3>
                          <a href={`/m/${encodeURIComponent(p.slug)}?journeyVersion=${p.journey_version}`}>
                            {p.slug} · v{p.journey_version}
                          </a>
                        </h3>
                        <span className="biz-chip">{p.visibility || '—'}</span>
                      </div>
                      {role === 'owner' && (
                        <div className="biz-actions">
                          <button
                            type="button"
                            onClick={() =>
                              void run(() =>
                                api(`${base}/publications/${encodeURIComponent(p.slug)}/withdraw`, 'POST')
                              )
                            }
                          >
                            Yayından kaldır
                          </button>
                        </div>
                      )}
                    </article>
                  ))}
                </section>
              )
              )}

              {business && (tab === 'Ayarlar' || tab === 'Marka Profilim') && (
                <section>
                  <h2 className="biz-section-title">Ayarlar</h2>
                  <p className="biz-section-lead">Marka kimliği ve yetkilendirme.</p>
                  {role === 'owner' && sectionLoading.members && !loadedSections.members ? (
                    <SectionLoading label="Üyeler yükleniyor…" />
                  ) : null}
                  {role === 'owner' ? (
                    <>
                      <form
                        className="biz-form"
                        onSubmit={submit(async (data) => {
                          // Apply confirmed server profiles immediately so header/overview
                          // BrandMarks refresh without waiting for the post-action reload.
                          if (logoFile) {
                            const withLogo = await uploadBusinessLogo(selected, logoFile);
                            setBusiness(withLogo);
                          }
                          const saved = await api<Business>(`${base}/settings`, 'PATCH', {
                            name: data.name,
                            description: data.description,
                          });
                          setBusiness(saved);
                          setLogoFile(null);
                          setLogoPreview((current) => {
                            if (current) URL.revokeObjectURL(current);
                            return null;
                          });
                          setNotice('Marka kimliği kaydedildi.');
                        })}
                      >
                        <label>
                          Marka adı
                          <input name="name" aria-label="Marka adı" defaultValue={business.name} required />
                        </label>
                        <label>
                          Açıklama
                          <input
                            name="description"
                            aria-label="Marka açıklaması"
                            defaultValue={business.description}
                          />
                        </label>
                        <label>
                          Marka avatarı
                          <input
                            aria-label="Marka avatarı"
                            type="file"
                            accept="image/png,image/jpeg,image/webp"
                            data-testid="biz-brand-logo-file"
                            onChange={(event) => {
                              const file = event.target.files?.[0] || null;
                              setLogoFile(file);
                              setLogoPreview((current) => {
                                if (current) URL.revokeObjectURL(current);
                                return file ? URL.createObjectURL(file) : null;
                              });
                            }}
                          />
                        </label>
                        <div className="biz-brand-logo-preview" data-testid="biz-brand-logo-preview">
                          <BrandMark
                            name={business.name}
                            logoUrl={logoPreview || business.logo_url}
                            cacheBust={logoPreview ? undefined : business.updated_at}
                          />
                          <span>{logoFile ? logoFile.name : business.logo_url ? 'Kayıtlı marka avatarı' : 'Varsayılan marka avatarı'}</span>
                        </div>
                        <button type="submit" className="biz-btn-primary" data-testid="biz-brand-save">
                          Marka kimliğini kaydet
                        </button>
                        {business.logo_url ? (
                          <button
                            type="button"
                            data-testid="biz-brand-logo-clear"
                            onClick={() =>
                              void run(() =>
                                api(`${base}/settings`, 'PATCH', {
                                  name: business.name,
                                  description: business.description,
                                  logoUrl: null,
                                })
                              )
                            }
                          >
                            Avatarı kaldır
                          </button>
                        ) : null}
                      </form>
                      <article className="biz-card">
                        <h3>Yetkililer</h3>
                        {members.map((m) => (
                          <p className="biz-card-meta" key={m.user_id}>
                            {m.user_id} · {m.role}
                            {m.role !== 'owner' && (
                              <>
                                {' '}
                                <button
                                  type="button"
                                  onClick={() => void run(() => api(`${base}/members/${m.user_id}`, 'DELETE'))}
                                >
                                  Yetkiyi kaldır
                                </button>
                              </>
                            )}
                          </p>
                        ))}
                        <form
                          className="biz-form"
                          onSubmit={submit((data) => api(`${base}/members`, 'PUT', data))}
                        >
                          <input name="userId" placeholder="Kullanıcı UUID" required />
                          <select name="role" defaultValue="viewer">
                            <option value="viewer">Viewer</option>
                            <option value="editor">Editor</option>
                          </select>
                          <button type="submit">Yetkiyi kaydet</button>
                        </form>
                      </article>
                    </>
                  ) : (
                    <p className="biz-empty">Kimlik ve yetki ayarları yalnız owner tarafından değiştirilebilir.</p>
                  )}
                </section>
              )}
            </div>
          </div>
        ) : null}
      </fieldset>
    </main>
  );
}

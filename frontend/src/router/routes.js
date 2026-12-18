/**
 * The route table. Every view is loaded on demand, so a visitor downloads only
 * the screens they actually open (regular users never fetch the admin console).
 *
 * Every route requires a signed-in session UNLESS it is marked `meta.public` —
 * the product decision is that nobody reaches /chat or anything else without
 * logging in first. Only /login, /register and the admin entrance are public.
 * See guards.js for how `meta` is enforced.
 */
const ChatView = () => import('@/features/chat/views/ChatView.vue')
const CollectionsView = () => import('@/features/collections/views/CollectionsView.vue')
const TracesView = () => import('@/features/observability/views/TracesView.vue')
const TraceDetailView = () => import('@/features/observability/views/TraceDetailView.vue')
const MetricsView = () => import('@/features/observability/views/MetricsView.vue')
const AnalyticsView = () => import('@/features/observability/views/AnalyticsView.vue')
const UsageView = () => import('@/features/observability/views/UsageView.vue')
const MCPView = () => import('@/features/mcp/views/MCPView.vue')
const EvalCompareView = () => import('@/features/evaluation/views/EvalCompareView.vue')
const LoginView = () => import('@/features/auth/views/LoginView.vue')
const RegisterView = () => import('@/features/auth/views/RegisterView.vue')
const AccountView = () => import('@/features/auth/views/AccountView.vue')
const StatusPage = () => import('@/views/StatusPage.vue')

const AdminLayout = () => import('@/features/admin/views/AdminLayout.vue')
const AdminLoginView = () => import('@/features/admin/views/AdminLoginView.vue')
const AdminOverview = () => import('@/features/admin/views/AdminOverview.vue')
const AdminUsers = () => import('@/features/admin/views/AdminUsers.vue')
const AdminDocuments = () => import('@/features/admin/views/AdminDocuments.vue')
const AdminRag = () => import('@/features/admin/views/AdminRag.vue')
const AdminDiagnostics = () => import('@/features/admin/views/AdminDiagnostics.vue')
const AdminTraceDiagnostics = () => import('@/features/admin/views/AdminTraceDiagnostics.vue')
const AdminAudit = () => import('@/features/admin/views/AdminAudit.vue')
const AdminConfig = () => import('@/features/admin/views/AdminConfig.vue')

export const routes = [
  { path: '/', redirect: '/chat' },
  { path: '/chat', name: 'chat', component: ChatView },
  { path: '/collections', name: 'collections', component: CollectionsView },
  { path: '/traces', name: 'traces', component: TracesView },
  { path: '/traces/:traceId', name: 'trace-detail', component: TraceDetailView, props: true },
  { path: '/metrics', name: 'metrics', component: MetricsView },
  // Platform telemetry moved inside the admin console; the old addresses still work.
  { path: '/analytics', redirect: '/admin/analytics' },
  { path: '/usage', redirect: '/admin/usage' },
  // The console's own entrance. Public, but only skips the sign-in for admins (see the guard).
  { path: '/admin/login', name: 'admin-login', component: AdminLoginView, meta: { public: true, adminLogin: true } },
  {
    path: '/admin',
    component: AdminLayout,
    meta: { requiresAdmin: true },
    children: [
      { path: '', name: 'admin-panel', component: AdminOverview },
      { path: 'users', name: 'admin-users', component: AdminUsers },
      { path: 'documents', name: 'admin-documents', component: AdminDocuments },
      { path: 'rag', name: 'admin-rag', component: AdminRag },
      { path: 'diagnostics', name: 'admin-diagnostics', component: AdminDiagnostics },
      { path: 'diagnostics/traces/:traceId', name: 'admin-diagnostics-trace', component: AdminTraceDiagnostics, props: true },
      { path: 'audit', name: 'admin-audit', component: AdminAudit },
      { path: 'config', name: 'admin-config', component: AdminConfig, meta: { requiresPlatform: true } },
      // Platform-wide telemetry: the API refuses a tenant admin, so the page does too.
      { path: 'analytics', name: 'analytics', component: AnalyticsView, meta: { requiresPlatform: true } },
      { path: 'usage', name: 'usage', component: UsageView, meta: { requiresPlatform: true } },
    ],
  },
  { path: '/account', name: 'account', component: AccountView },
  { path: '/eval-compare', name: 'eval-compare', component: EvalCompareView },
  { path: '/mcp', name: 'mcp', component: MCPView },
  { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
  { path: '/register', name: 'register', component: RegisterView, meta: { public: true } },
  { path: '/forbidden', name: 'forbidden', component: StatusPage, props: { kind: 'forbidden' } },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: StatusPage, props: { kind: 'not-found' } },
]

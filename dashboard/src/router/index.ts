import { createRouter, createWebHashHistory, isNavigationFailure, NavigationFailureType } from 'vue-router';
import MainRoutes from './MainRoutes';
import AuthRoutes from './AuthRoutes';
import { useAuthStore } from '@/stores/auth';
import { useRouterLoadingStore } from '@/stores/routerLoading';
import { getPluginInstallReturnUrl, hasPluginInstallLink } from '@/utils/pluginInstallLink.mjs';

export const router = createRouter({
  history: createWebHashHistory(import.meta.env.BASE_URL),
  routes: [
    MainRoutes,
    AuthRoutes
  ]
});

interface AuthStore {
  username: string;
  returnUrl: string | null;
  login(
    username: string,
    password: string,
    code?: string,
    trustDeviceToken?: boolean,
  ): Promise<void | 'totp_required' | 'upgrade_recovery_required'>;
  logout(): void;
  has_token(): boolean;
}

router.beforeEach(async (to, from, next) => {
  if (from.name && from.path !== to.path) {
    useRouterLoadingStore().start(to);
  }

  const publicPages = ['/auth/login', '/auth/setup'];
  const authRequired = !publicPages.includes(to.path);
  const auth: AuthStore = useAuthStore();

  // 如果用户已登录且试图访问登录页面，则重定向到首页
  if (to.path === '/auth/login' && auth.has_token()) {
    return next(getPluginInstallReturnUrl(router, to.query.redirect) || '/welcome');
  }

  if (to.matched.some((record) => record.meta.requiresAuth)) {
    if (authRequired && !auth.has_token()) {
      auth.returnUrl = to.fullPath;
      if (hasPluginInstallLink(to)) {
        return next({ path: '/auth/login', query: { redirect: to.fullPath } });
      }
      return next('/auth/login');
    }
    return next();
  } else {
    next();
  }
});

router.afterEach((to, _from, failure) => {
  // Returning to the current page supersedes a pending route even if no guard ran.
  const loading = useRouterLoadingStore();
  if (!failure || isNavigationFailure(failure, NavigationFailureType.duplicated)) {
    loading.finish();
  } else {
    loading.finish(to);
  }
});

router.onError((_error, to) => {
  useRouterLoadingStore().finish(to);
});

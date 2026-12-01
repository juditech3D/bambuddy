import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Loader2, Printer as PrinterIcon, LogOut, Check } from 'lucide-react';
import { api, type TigerStudioImportResult } from '../api/client';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';

const inputClass =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

export function TigerStudioSettings() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission, loading: authLoading } = useAuth();
  const canUpdate = !authLoading && hasPermission('settings:update');
  const canAddPrinters = !authLoading && hasPermission('printers:create');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPrinters, setShowPrinters] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [results, setResults] = useState<TigerStudioImportResult[] | null>(null);

  const { data: status, isLoading } = useQuery({
    queryKey: ['tigerstudio-status'],
    queryFn: api.getTigerStudioStatus,
  });

  const printersQuery = useQuery({
    queryKey: ['tigerstudio-printers'],
    queryFn: api.getTigerStudioPrinters,
    enabled: showPrinters && !!status?.connected,
    retry: false,
  });

  const login = useMutation({
    mutationFn: () => api.loginTigerStudio(email, password),
    onSuccess: (data) => {
      queryClient.setQueryData(['tigerstudio-status'], data);
      setPassword('');
      showToast(t('tigerStudio.connected', { email: data.email ?? '' }));
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const logout = useMutation({
    mutationFn: api.logoutTigerStudio,
    onSuccess: (data) => {
      queryClient.setQueryData(['tigerstudio-status'], data);
      queryClient.removeQueries({ queryKey: ['tigerstudio-printers'] });
      setShowPrinters(false);
      setResults(null);
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const importPrinters = useMutation({
    mutationFn: () => api.importTigerStudioPrinters(selected),
    onSuccess: (data) => {
      setResults(data);
      setSelected([]);
      queryClient.invalidateQueries({ queryKey: ['printers'] });
      queryClient.invalidateQueries({ queryKey: ['tigerstudio-printers'] });
      const added = data.filter((r) => r.status === 'added').length;
      showToast(t('tigerStudio.importDone', { count: added }), added > 0 ? 'success' : 'error');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const toggle = (id: string) =>
    setSelected((current) => (current.includes(id) ? current.filter((x) => x !== id) : [...current, id]));

  const resultLabel = (r: TigerStudioImportResult) => {
    switch (r.status) {
      case 'added':
        return t('tigerStudio.resultAdded');
      case 'exists':
        return t('tigerStudio.resultExists');
      case 'not_found':
        return t('tigerStudio.resultNotFound');
      default:
        return r.error ? `${t('tigerStudio.resultFailed')} ${r.error}` : t('tigerStudio.resultFailed');
    }
  };

  return (
    <Card id="card-tigerstudio">
      <CardHeader>
        <h2 className="text-lg font-semibold text-white">{t('tigerStudio.title')}</h2>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-bambu-gray">{t('tigerStudio.description')}</p>

        {isLoading ? (
          <Loader2 className="w-4 h-4 animate-spin text-bambu-gray" />
        ) : status?.connected ? (
          <>
            <div className="flex items-center justify-between gap-2">
              <p className="text-sm text-white flex items-center gap-2">
                <Check className="w-4 h-4 text-bambu-green" />
                {t('tigerStudio.connectedAs', { email: status.email ?? '' })}
              </p>
              {canUpdate && (
                <Button variant="secondary" size="sm" onClick={() => logout.mutate()} disabled={logout.isPending}>
                  <LogOut className="w-4 h-4 mr-1" />
                  {t('tigerStudio.disconnect')}
                </Button>
              )}
            </div>

            {canAddPrinters && !showPrinters && (
              <Button size="sm" onClick={() => setShowPrinters(true)}>
                <PrinterIcon className="w-4 h-4 mr-1" />
                {t('tigerStudio.importPrinters')}
              </Button>
            )}

            {showPrinters && (
              <div className="space-y-2">
                {printersQuery.isLoading && <Loader2 className="w-4 h-4 animate-spin text-bambu-gray" />}
                {printersQuery.error && (
                  <p className="text-sm text-red-400">{(printersQuery.error as Error).message}</p>
                )}
                {printersQuery.data && printersQuery.data.length === 0 && (
                  <p className="text-sm text-bambu-gray">{t('tigerStudio.noPrinters')}</p>
                )}
                {printersQuery.data?.map((p) => (
                  <label
                    key={p.device_id}
                    className={`flex items-start gap-2 text-sm ${p.importable ? 'text-white cursor-pointer' : 'text-bambu-gray'}`}
                  >
                    <input
                      type="checkbox"
                      className="mt-1"
                      disabled={!p.importable}
                      checked={selected.includes(p.device_id)}
                      onChange={() => toggle(p.device_id)}
                    />
                    <span>
                      {p.name}
                      {p.model ? ` · ${p.model}` : ''}
                      <span className="block text-xs text-bambu-gray">
                        {p.ip_address ?? '?'} · {p.serial_number ?? '?'}
                        {p.already_added && ` · ${t('tigerStudio.alreadyAdded')}`}
                        {!p.already_added && !p.has_access_code && ` · ${t('tigerStudio.noAccessCode')}`}
                      </span>
                    </span>
                  </label>
                ))}
                {printersQuery.data && printersQuery.data.length > 0 && (
                  <Button
                    size="sm"
                    onClick={() => importPrinters.mutate()}
                    disabled={selected.length === 0 || importPrinters.isPending}
                  >
                    {importPrinters.isPending && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}
                    {t('tigerStudio.importSelected', { count: selected.length })}
                  </Button>
                )}
                {results && (
                  <ul className="text-xs space-y-1">
                    {results.map((r) => (
                      <li key={r.device_id} className={r.status === 'failed' ? 'text-red-400' : 'text-bambu-gray'}>
                        {r.name} : {resultLabel(r)}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-xs text-bambu-gray">{t('tigerStudio.importHelp')}</p>
              </div>
            )}
          </>
        ) : canUpdate ? (
          <form
            className="space-y-2"
            onSubmit={(e) => {
              e.preventDefault();
              login.mutate();
            }}
          >
            <input
              type="email"
              autoComplete="username"
              className={inputClass}
              placeholder={t('tigerStudio.email')}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            <input
              type="password"
              autoComplete="current-password"
              className={inputClass}
              placeholder={t('tigerStudio.password')}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <Button type="submit" size="sm" disabled={!email || !password || login.isPending}>
              {login.isPending && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}
              {t('tigerStudio.connect')}
            </Button>
            <p className="text-xs text-bambu-gray">{t('tigerStudio.passwordHelp')}</p>
          </form>
        ) : (
          <p className="text-sm text-bambu-gray">{t('tigerStudio.notConnected')}</p>
        )}
      </CardContent>
    </Card>
  );
}

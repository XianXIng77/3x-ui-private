import { useEffect, useId, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { FormProvider, useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { Alert, Button, Form, Input, InputNumber, Modal, Spin, Tabs } from 'antd';
import {
  ArrowLeftOutlined,
  EyeInvisibleOutlined,
  EyeOutlined,
  HistoryOutlined,
  LinkOutlined,
  LoadingOutlined,
  PlayCircleOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
} from '@ant-design/icons';

import { useServerIPv4 } from '@/api/queries/useStatusQuery';
import { FormField, rhfZodValidate } from '@/components/form/rhf';
import { keys } from '@/api/queryKeys';
import {
  parameters,
  progress,
  previewTask,
  startTask,
  useTasks,
  type Parameters,
  type ReviewData,
} from './preflight';
import { TaskDetails, TaskHistory } from './PreflightTasks';
import { readToken, rememberToken } from './tokenStore';
import './Preflight.css';

function ParameterForm({
  id,
  onReview,
}: {
  id: string;
  onReview: (data: Parameters) => Promise<void>;
}) {
  const { t } = useTranslation();
  const permissionsId = useId();
  const form = useForm<Parameters>({
    defaultValues: { domain: '', port: 8443, ip: '', token: '', email: '' },
  });
  const { setValue } = form;
  const { data: serverIp, isFetching } = useServerIPv4();
  const ip = parameters.shape.ip.safeParse(serverIp).data;
  const ipEdited = useRef(false);
  const tokenEdited = useRef(false);
  const [storageError, setStorageError] = useState(false);
  const [reveal, setReveal] = useState(false);

  useEffect(() => {
    if (ip && !ipEdited.current) setValue('ip', ip, { shouldValidate: true });
  }, [ip, setValue]);

  useEffect(() => {
    let active = true;
    void readToken()
      .then((token) => {
        if (active && !tokenEdited.current && token) setValue('token', token);
      })
      .catch(() => {
        if (active) setStorageError(true);
      });
    return () => {
      active = false;
    };
  }, [setValue]);

  function changeToken(value: unknown) {
    tokenEdited.current = true;
    const token = parameters.shape.token.safeParse(value);
    if (!token.success && value !== '') return;
    void rememberToken(token.data ?? '').then(
      () => setStorageError(false),
      () => setStorageError(true),
    );
  }

  return (
    <FormProvider {...form}>
      <Form
        id={id}
        autoComplete="off"
        layout="vertical"
        className="preflight-form"
        onFinish={form.handleSubmit((data) => onReview(parameters.parse(data)))}
      >
        <Alert type="info" showIcon title={t('pages.inbounds.preflight.notice')} />
        <div className="preflight-pair">
          <FormField
            name="domain"
            required
            label={t('pages.inbounds.preflight.domain')}
            rules={{ validate: rhfZodValidate(parameters.shape.domain) }}
          >
            <Input dir="ltr" autoComplete="off" placeholder="sg-01.example.com" />
          </FormField>
          <FormField
            name="port"
            required
            label={t('pages.inbounds.preflight.port')}
            rules={{ validate: rhfZodValidate(parameters.shape.port) }}
          >
            <InputNumber dir="ltr" style={{ width: '100%' }} controls={false} placeholder="8443" />
          </FormField>
        </div>
        <FormField
          name="ip"
          required
          label={t('pages.inbounds.preflight.ip')}
          onAfterChange={() => {
            ipEdited.current = true;
          }}
          rules={{ validate: rhfZodValidate(parameters.shape.ip) }}
        >
          <Input
            dir="ltr"
            placeholder={isFetching ? t('loading') : (ip ?? t('pages.inbounds.preflight.manualIp'))}
            autoComplete="off"
          />
        </FormField>
        <FormField
          name="token"
          required
          label={
            <span className="preflight-token-label">
              <span>Cloudflare API Token</span>
              <a
                className="preflight-token-link"
                href="https://dash.cloudflare.com/profile/api-tokens"
                target="_blank"
                rel="noopener noreferrer"
              >
                {t('pages.inbounds.preflight.getToken')} <LinkOutlined aria-hidden />
              </a>
              <span id={permissionsId} className="preflight-permissions">
                {t('pages.inbounds.preflight.permissions')}
              </span>
            </span>
          }
          extra={
            storageError ? (
              <span role="status" className="preflight-pending">
                {t('pages.inbounds.preflight.storageError')}
              </span>
            ) : (
              t('pages.inbounds.preflight.remember')
            )
          }
          onAfterChange={changeToken}
          rules={{ validate: rhfZodValidate(parameters.shape.token) }}
        >
          <Input
            dir="ltr"
            aria-label="Cloudflare API Token"
            aria-describedby={permissionsId}
            allowClear
            autoComplete="off"
            spellCheck={false}
            className={reveal ? undefined : 'preflight-token'}
            placeholder="cfut_m8V2pQ7xR4nZ6aK9dL3sT5wB1cF0hJ2yU8eM4qX7P9vN3k"
            suffix={
              <Button
                type="text"
                size="small"
                aria-label={t('pages.inbounds.preflight.toggleToken')}
                aria-pressed={reveal}
                onClick={() => setReveal(!reveal)}
                icon={reveal ? <EyeOutlined aria-hidden /> : <EyeInvisibleOutlined aria-hidden />}
              />
            }
          />
        </FormField>
        <FormField
          name="email"
          label={t('pages.inbounds.preflight.email')}
          rules={{ validate: rhfZodValidate(parameters.shape.email) }}
        >
          <Input dir="ltr" inputMode="email" autoComplete="off" placeholder="ops@example.com" />
        </FormField>
      </Form>
    </FormProvider>
  );
}

function Review({
  review,
  cancel,
  start,
  busy,
}: {
  review: ReviewData;
  cancel: () => void;
  start: (confirmation: string) => void;
  busy: boolean;
}) {
  const { t } = useTranslation();
  const [confirmation, setConfirmation] = useState('');
  const {
    target,
    plan: { overwrite, oldIp, proxied },
  } = review;
  return (
    <Modal
      open
      centered
      rootClassName="notranslate"
      width={460}
      title={t('pages.inbounds.preflight.review')}
      onCancel={cancel}
      cancelText={t('pages.inbounds.preflight.edit')}
      onOk={() => start(confirmation.trim())}
      confirmLoading={busy}
      cancelButtonProps={{ disabled: busy }}
      closable={!busy}
      keyboard={!busy}
      mask={{ closable: !busy }}
      okText={t('pages.inbounds.preflight.confirm')}
      okButtonProps={{ disabled: !!overwrite && confirmation.trim() !== target.domain }}
    >
      <dl className="preflight-summary">
        <dt>{t('pages.inbounds.preflight.domain')}</dt>
        <dd>
          <bdi>{target.domain}</bdi>
        </dd>
        <dt>DNS · A</dt>
        <dd dir="ltr">
          {overwrite && (
            <del>
              {oldIp}
              {proxied ? ' (Cloudflare Proxy)' : ''}
            </del>
          )}{' '}
          {target.ip}
        </dd>
        <dt>{t('pages.inbounds.preflight.port')}</dt>
        <dd>{target.port}</dd>
        {target.email && (
          <>
            <dt>{t('pages.inbounds.preflight.email')}</dt>
            <dd>
              <bdi>{target.email}</bdi>
            </dd>
          </>
        )}
      </dl>
      <p>{t('pages.inbounds.preflight.effects')}</p>
      {overwrite && (
        <label className="preflight-overwrite">
          {t('pages.inbounds.preflight.retype')}
          <Input
            dir="ltr"
            value={confirmation}
            onChange={(e) => setConfirmation(e.target.value)}
            autoComplete="off"
          />
        </label>
      )}
      <Alert
        showIcon
        type="warning"
        title={
          <>
            {t('pages.inbounds.preflight.consent')}{' '}
            <a href="https://letsencrypt.org/repository/" target="_blank" rel="noopener noreferrer">
              Let’s Encrypt <LinkOutlined aria-hidden />
            </a>
          </>
        }
      />
    </Modal>
  );
}

export default function PreflightButton({ isMobile }: { isMobile: boolean }) {
  const { t } = useTranslation();
  const formId = useId();
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState('new');
  const [review, setReview] = useState<ReviewData>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const client = useQueryClient();
  const query = useTasks();
  const tasks = query.data ?? [];
  const [selectedId, setSelected] = useState<string>();
  const selected = tasks.find((task) => task.id === selectedId);
  const latest = tasks[0];
  const running = latest?.state === 'running';

  function show() {
    setError('');
    setTab(running ? 'history' : 'new');
    setSelected(running ? latest.id : undefined);
    setOpen(true);
    void query.refetch();
  }

  async function preview(target: Parameters) {
    if (busy || running) return;
    setBusy(true);
    setError('');
    try {
      setReview({ target, plan: await previewTask(target) });
    } catch (err) {
      setError(err instanceof Error ? err.message : t('pages.inbounds.preflight.unavailable'));
    } finally {
      setBusy(false);
    }
  }

  async function start(confirmation: string) {
    if (!review || running || busy) return;
    setBusy(true);
    try {
      const next = await startTask(review, confirmation);
      const queryKey = keys.inbounds.preflight();
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, next);
      setSelected(next[0].id);
      setTab('history');
    } catch (err) {
      setError(err instanceof Error ? err.message : t('pages.inbounds.preflight.unavailable'));
      void query.refetch();
    } finally {
      setReview(undefined);
      setBusy(false);
    }
  }

  const history = tab === 'history';
  const buttonLabel = t('pages.inbounds.preflight.button');
  const progressLabel = running ? `${progress(latest).percent}%` : null;
  const label = progressLabel ? `${buttonLabel} ${progressLabel}` : buttonLabel;
  return (
    <>
      <Button
        translate="no"
        type="primary"
        onClick={show}
        icon={running ? <LoadingOutlined aria-hidden /> : <SafetyCertificateOutlined aria-hidden />}
        aria-label={label}
      >
        {isMobile ? progressLabel : label}
      </Button>
      <Modal
        open={open}
        centered
        destroyOnHidden
        width={580}
        className="preflight-modal"
        rootClassName="notranslate"
        title={t('pages.inbounds.preflight.title')}
        onCancel={() => {
          if (!busy) setOpen(false);
        }}
        closable={!busy}
        footer={
          history ? (
            <div className="preflight-footer">
              {selected && (
                <Button
                  type="link"
                  icon={<ArrowLeftOutlined aria-hidden />}
                  onClick={() => setSelected(undefined)}
                >
                  {t('pages.inbounds.preflight.history')}
                </Button>
              )}
              <Button onClick={() => setOpen(false)}>{t('close')}</Button>
            </div>
          ) : (
            <>
              <Button disabled={busy} onClick={() => setOpen(false)}>
                {t('cancel')}
              </Button>
              <Button
                type="primary"
                icon={<PlayCircleOutlined aria-hidden />}
                htmlType="submit"
                loading={busy}
                disabled={running || query.isError || query.isPending || !!review}
                form={formId}
              >
                {t('pages.inbounds.preflight.run')}
              </Button>
            </>
          )
        }
      >
        {(query.isError || error) && (
          <Alert
            type="error"
            showIcon
            title={error || query.error?.message || t('pages.inbounds.preflight.unavailable')}
          />
        )}
        <Tabs
          activeKey={tab}
          onTabClick={(key) => {
            if (key === 'history') setSelected(undefined);
          }}
          onChange={(key) => {
            setTab(key);
            setSelected(undefined);
          }}
          items={[
            {
              key: 'new',
              label: t('pages.inbounds.preflight.new'),
              icon: <SettingOutlined aria-hidden />,
              disabled: running || busy,
              children: <ParameterForm key={latest?.id} id={formId} onReview={preview} />,
            },
            {
              key: 'history',
              label: `${t('pages.inbounds.preflight.history')} (${tasks.length})`,
              icon: <HistoryOutlined aria-hidden />,
              disabled: busy,
              children: query.isPending ? (
                <Spin />
              ) : selected ? (
                <TaskDetails task={selected} />
              ) : (
                <TaskHistory tasks={tasks} onSelect={(task) => setSelected(task.id)} />
              ),
            },
          ]}
        />
      </Modal>
      {review && (
        <Review
          review={review}
          busy={busy}
          cancel={() => {
            if (!busy) setReview(undefined);
          }}
          start={start}
        />
      )}
    </>
  );
}

import { useTranslation } from 'react-i18next';
import { Empty, Progress, Tag } from 'antd';
import {
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  LoadingOutlined,
  RightOutlined,
} from '@ant-design/icons';

import { progress, steps, type Task } from './preflight';

const colors = { running: 'processing', success: 'success', failed: 'error', pending: 'warning' };

function TaskSummary({ task }: { task: Task }) {
  const { t, i18n } = useTranslation();
  const { state, percent, current } = progress(task);
  const date = new Date(task.started);
  return (
    <div className="preflight-summary-block" translate="no">
      <div className="preflight-line">
        <strong>
          <bdi>{task.domain}</bdi>
        </strong>
        <Tag color={colors[state]}>{t(`pages.inbounds.preflight.${state}`)}</Tag>
      </div>
      <div className="preflight-line preflight-meta">
        <bdi>
          {task.ip}:{task.port}
        </bdi>
        <time dateTime={date.toISOString()}>
          {date.toLocaleString(i18n.language, {
            dateStyle: 'short',
            timeStyle: 'short',
            hour12: false,
          })}
        </time>
      </div>
      <div className="preflight-line preflight-stage">
        <span role="status">
          {current === steps.length
            ? t('pages.inbounds.preflight.complete')
            : t(`pages.inbounds.preflight.${steps[current]}`)}
        </span>
        <strong>{`${percent}%`}</strong>
      </div>
      <Progress
        percent={percent}
        showInfo={false}
        size="small"
        status={
          state === 'failed'
            ? 'exception'
            : state === 'running'
              ? 'active'
              : state === 'success'
                ? 'success'
                : 'normal'
        }
        strokeColor={state === 'pending' ? 'var(--ant-color-warning)' : undefined}
      />
    </div>
  );
}

export function TaskHistory({
  tasks,
  onSelect,
}: {
  tasks: Task[];
  onSelect: (task: Task) => void;
}) {
  const { t } = useTranslation();
  if (!tasks.length)
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noData')} />;
  return (
    <div className="preflight-history">
      {tasks.map((task) => (
        <button type="button" key={task.id} onClick={() => onSelect(task)}>
          <TaskSummary task={task} />
          <RightOutlined aria-hidden />
        </button>
      ))}
    </div>
  );
}

export function TaskDetails({ task }: { task: Task }) {
  const { t, i18n } = useTranslation();
  const { state, current } = progress(task);
  return (
    <div className="preflight-details">
      <TaskSummary task={task} />
      <ol>
        {steps.map((step, index) => {
          const done = task.done[step];
          const status = done
            ? 'success'
            : step === 'verify' && task.skipped
              ? 'pending'
              : index === current
                ? state
                : 'waiting';
          const date = new Date(done ?? 0);
          return (
            <li key={step} className={`preflight-${status}`}>
              {status === 'success' ? (
                <CheckCircleFilled aria-hidden />
              ) : status === 'running' ? (
                <LoadingOutlined aria-hidden />
              ) : status === 'failed' ? (
                <CloseCircleFilled aria-hidden />
              ) : (
                <ClockCircleOutlined aria-hidden />
              )}
              <span>{t(`pages.inbounds.preflight.${step}`)}</span>
              {done ? (
                <time
                  dateTime={date.toISOString()}
                  aria-label={t('pages.inbounds.preflight.success')}
                >
                  {date.toLocaleTimeString(i18n.language, { hour12: false })}
                </time>
              ) : (
                <span>{t(`pages.inbounds.preflight.${status}`)}</span>
              )}
            </li>
          );
        })}
      </ol>
      <p className={`preflight-note preflight-${state}`}>
        {task.error || t(`pages.inbounds.preflight.${state}Note`)}
      </p>
    </div>
  );
}

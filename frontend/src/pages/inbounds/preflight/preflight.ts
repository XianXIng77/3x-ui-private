import { useQuery } from '@tanstack/react-query';
import { z } from 'zod';
import { keys } from '@/api/queryKeys';
import { HttpUtil } from '@/utils';

const key = 'pages.inbounds.preflight.';
const domain = z
  .string()
  .trim()
  .toLowerCase()
  .transform((value) => value.replace(/\.$/, ''))
  .refine(
    (name) =>
      name.length <= 253 &&
      name.split('.').length >= 3 &&
      name.split('.').every((part) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)),
    key + 'invalidDomain',
  );

function isPublicIPv4(ip: string) {
  const [a, b, c] = ip.split('.').map(Number);
  return (
    a > 0 &&
    a < 224 &&
    a !== 10 &&
    a !== 127 &&
    !(a === 100 && b >= 64 && b <= 127) &&
    !(a === 169 && b === 254) &&
    !(a === 172 && b >= 16 && b <= 31) &&
    !(a === 192 && (b === 168 || (b === 0 && (c === 0 || c === 2)))) &&
    !(a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) &&
    !(a === 203 && b === 0 && c === 113)
  );
}

export const parameters = z.object({
  domain,
  port: z
    .number({ error: key + 'invalidPort' })
    .int(key + 'invalidPort')
    .min(1, key + 'invalidPort')
    .max(65535, key + 'invalidPort'),
  ip: z
    .string()
    .trim()
    .pipe(z.ipv4(key + 'invalidIp'))
    .refine(isPublicIPv4, key + 'invalidIp'),
  token: z
    .string()
    .trim()
    .regex(/^[a-zA-Z0-9_.-]{20,256}$/, key + 'invalidToken'),
  email: z
    .string()
    .trim()
    .max(254, key + 'invalidEmail')
    .regex(/^(?:[^\s@-][^\s@]*@[^\s@]+)?$/, key + 'invalidEmail'),
});

export type Parameters = z.infer<typeof parameters>;

export const steps = [
  'environment',
  'dns',
  'resolve',
  'issue',
  'schedule',
  'deploy',
  'verify',
  'dryRun',
] as const;

const task = parameters.pick({ domain: true, ip: true, port: true }).extend({
  id: z.string().min(1),
  started: z.number().int().nonnegative(),
  state: z.enum(['running', 'success', 'failed', 'pending']),
  step: z.enum(steps),
  done: z.partialRecord(z.enum(steps), z.number().int().nonnegative()),
  skipped: z.boolean(),
  error: z.string().optional(),
});
const tasks = task.array().max(20);
export type Task = z.infer<typeof task>;
const plan = z.object({
  digest: z.string().regex(/^[0-9a-f]{64}$/),
  overwrite: z.boolean(),
  proxied: z.boolean(),
  oldIp: z.string(),
});
export type ReviewData = { target: Parameters; plan: z.infer<typeof plan> };

export function progress(task: Task) {
  const count = Object.keys(task.done).length;
  return {
    state: task.state,
    current: task.state === 'success' ? steps.length : steps.indexOf(task.step),
    percent: Math.round((100 * count) / steps.length),
  };
}

const path = '/panel/api/inbounds/preflight';
const options = { silent: true, headers: { 'Content-Type': 'application/json' }, timeout: 28000 };

export function useTasks() {
  return useQuery({
    queryKey: keys.inbounds.preflight(),
    queryFn: async ({ signal }) => {
      const response = await HttpUtil.get(path, undefined, { silent: true, signal, timeout: 8000 });
      if (!response.success) throw new Error(response.msg);
      return tasks.parse(response.obj);
    },
    retry: false,
    refetchInterval: (query) => (query.state.data?.[0]?.state === 'running' ? 2000 : false),
  });
}

export async function previewTask(data: Parameters) {
  const response = await HttpUtil.post(path + '/preview', data, options);
  if (!response.success) throw new Error(response.msg);
  return plan.parse(response.obj);
}

export async function startTask(review: ReviewData, confirmation: string) {
  const response = await HttpUtil.post(
    path + '/start',
    {
      ...review.target,
      digest: review.plan.digest,
      confirmed: true,
      confirmation,
    },
    options,
  );
  if (!response.success) throw new Error(response.msg);
  return tasks.min(1).parse(response.obj);
}

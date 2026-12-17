import { TlsStreamSettingsSchema } from '@/schemas/protocols/security/tls';

const PREFLIGHT_CERTIFICATE_DIRECTORY = '/root/cert/current';
export const PREFLIGHT_CERTIFICATE_FILE = `${PREFLIGHT_CERTIFICATE_DIRECTORY}/fullchain.pem`;
export const PREFLIGHT_PRIVATE_KEY_FILE = `${PREFLIGHT_CERTIFICATE_DIRECTORY}/privkey.pem`;

function defaultCertificate(): Record<string, unknown> {
  return {
    useFile: true,
    certificateFile: PREFLIGHT_CERTIFICATE_FILE,
    keyFile: PREFLIGHT_PRIVATE_KEY_FILE,
    certificate: [],
    key: [],
    ocspStapling: 0,
    oneTimeLoading: false,
    usage: 'encipherment',
    buildChain: false,
  };
}

export function createTlsSettingsWithDefaultCert(network?: string): Record<string, unknown> {
  const tls = TlsStreamSettingsSchema.parse({}) as Record<string, unknown>;
  tls.certificates = [defaultCertificate()];
  const settings =
    tls.settings && typeof tls.settings === 'object' && !Array.isArray(tls.settings)
      ? { ...(tls.settings as Record<string, unknown>) }
      : {};
  settings.fingerprint = 'chrome';
  tls.settings = settings;
  /* WebSocket bootstraps over HTTP/1.1: the schema default ALPN
   * ['h2','http/1.1'] makes the server negotiate h2 (see issue #6782). */
  if (network === 'ws') {
    tls.alpn = ['http/1.1'];
  }
  return tls;
}

// MASQUE serves HTTP/3 over QUIC by default, so it takes Hysteria's QUIC-ready TLS.
export function createMasqueTlsSettingsWithDefaultCert(): Record<string, unknown> {
  return createHysteriaTlsSettingsWithDefaultCert();
}

export function createHysteriaTlsSettingsWithDefaultCert(): Record<string, unknown> {
  const tls = createTlsSettingsWithDefaultCert();
  tls.alpn = ['h3'];

  const settings =
    tls.settings && typeof tls.settings === 'object' && !Array.isArray(tls.settings)
      ? { ...(tls.settings as Record<string, unknown>) }
      : {};
  settings.fingerprint = '';
  tls.settings = settings;

  return tls;
}

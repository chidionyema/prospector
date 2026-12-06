import Image from 'next/image';
import Link from 'next/link';
import { track } from '@/lib/analytics';
import { packImage } from '@/lib/sectorImage';
import type { Pack } from '@/lib/api/client';
import styles from './EditorialHero.module.css';

export function EditorialHero({ featured }: { featured?: Pack }) {
  return (
    <section className={styles.hero} aria-labelledby="editorial-headline">
      <div className={styles.heroInner}>
        <div className={styles.heroCopy}>
          <p className={styles.eyebrow}><span aria-hidden="true" />Research before the leap</p>
          <h1 id="editorial-headline">Build a business on <em>better questions.</em></h1>
          <p className={styles.heroLead}>
            The idea is the easy part. What matters is the evidence underneath it,
            the objections it survives, and whether you can execute it.
          </p>
          <div className={styles.heroActions}>
            <Link className={styles.primaryAction} href="#catalog">Browse the packs <span aria-hidden="true">↗</span></Link>
            <Link className={styles.quietAction} href="/sample" onClick={() => track('sample_cta_clicked')}>
              Read a free sample <span aria-hidden="true">↗</span>
            </Link>
            <Link className={styles.quietAction} href="/how-it-works">The method <span aria-hidden="true">↗</span></Link>
          </div>
          <p className={styles.heroNote}>Research is evidence to assess, not a guarantee of results.</p>
        </div>
        <div className={styles.heroVisual}>
          <div className={styles.coverBacking} aria-hidden="true" />
          <Link
            className={styles.heroDocument}
            href={featured ? `/pack/${featured.id}` : '/sample'}
            onClick={() => featured ? track('featured_click', featured.id) : track('sample_cta_clicked')}
          >
            <span className={styles.documentTop}>Mumchimp / Field notes</span>
            <span className={styles.documentImage}>
              <Image
                src={featured ? packImage(featured) : '/pack/0c6c74267f7485a3.jpg'}
                alt=""
                fill
                sizes="(max-width: 900px) 160px, 320px"
              />
            </span>
            <span className={styles.documentBottom}>{featured?.title ?? 'Read a research sample'}</span>
          </Link>
          <div className={styles.stickyLabel} aria-hidden="true">
            <span className={styles.stickyIndex}>The point</span>
            Don&apos;t fall in love<br />with the first answer.
          </div>
        </div>
      </div>
    </section>
  );
}

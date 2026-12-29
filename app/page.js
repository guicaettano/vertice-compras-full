"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Layers3, FileSpreadsheet, ListChecks, Truck, Menu, X } from "lucide-react";
import { example } from "@/lib/exemplo";
import styles from "./landing.module.css";

const steps = [
  { title: "Enviar a lista", label: "Quantidade", icon: FileSpreadsheet, heading: "Você envia a lista de reposição.", copy: "Informe as peças, as quantidades e as marcas que sua loja aceita. A gente pede as cotações e acompanha o retorno dos fornecedores." },
  { title: "Aprovar a compra", label: "Subtotal cotado", icon: ListChecks, heading: "Você recebe a compra pronta para aprovar.", copy: "O Vértice confere referência, aplicação e embalagem. A proposta mostra o que comprar de cada fornecedor, os preços e o que ainda depende de confirmação." },
  { title: "Acompanhar a entrega", label: "Situação", icon: Truck, heading: "A gente acompanha os pedidos.", copy: "Com a sua aprovação, confirmamos os pedidos com os fornecedores e avisamos se a disponibilidade, o preço ou o prazo mudar." },
];
const currency = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const rows = example.rows.slice(-2);

function Preview({ index }) {
  const { icon: Icon, label, title } = steps[index];
  return <div className={styles.preview}>
    <div className={styles.sheet}>
      <div className={styles.sheetHeader}><Icon size={23}/> {title}</div>
      <small>Reposição de exemplo</small>
      <div className={styles.sheetRow}><b>Peça solicitada</b><b>{label}</b></div>
      {rows.map(row => <div className={styles.sheetRow} key={row.code}><span>{row.description}<small>{row.code}</small></span>
        <strong>{[row.quantity, currency.format(row.subtotal), "Em entrega"][index]}</strong></div>)}
    </div>
  </div>;
}

export default function Landing() {
  const [menu, setMenu] = useState(false);
  const [solid, setSolid] = useState(false);
  const [active, setActive] = useState(0);
  const hero = useRef(null);
  const panels = useRef([]);

  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => setSolid(!entry.isIntersecting), { rootMargin: "-68px 0px 0px" });
    observer.observe(hero.current);
    const stages = new IntersectionObserver(entries => {
      for (const entry of entries) if (entry.isIntersecting) setActive(Number(entry.target.dataset.step));
    }, { rootMargin: "-37% 0px -37% 0px" });
    panels.current.forEach(el => stages.observe(el));
    return () => {
      observer.disconnect();
      stages.disconnect();
    };
  }, []);

  return <main className={styles.page}>
    <header className={styles.header} data-solid={solid || menu} onKeyDown={e => { if (e.key === "Escape") { setMenu(false); e.currentTarget.querySelector("button")?.focus(); } }}>
      <Link className={styles.brand} href="#inicio"><Layers3/>Vértice <span>Compras</span></Link>
      <nav className={styles.links} aria-label="Navegação principal"><a href="#servico">O serviço</a><a href="#processo">Como funciona</a></nav>
      <a className={styles.action} href="/compras">Planejar compras</a>
      <button className={styles.toggle} type="button" aria-label={menu ? "Fechar menu" : "Abrir menu"} aria-expanded={menu} aria-controls="menu-mobile" onClick={() => setMenu(!menu)}>{menu ? <X/> : <Menu/>}</button>
      {menu && <nav id="menu-mobile" className={styles.mobile} aria-label="Navegação móvel" onClick={() => setMenu(false)}><a href="#servico">O serviço</a><a href="#processo">Como funciona</a></nav>}
    </header>
    <section className={styles.hero} ref={hero} id="inicio">
      <div className={styles.heroFrame}>
        <div className={styles.greeting}>Reposição de auto e motopeças para lojas e oficinas</div>
        <div className={styles.heroCopy}>
          <h1>Mande sua lista.<br/>A gente cuida da compra.</h1>
          <p>Cotamos com seus fornecedores, conferimos as peças e montamos a compra. Você aprova e o Vértice acompanha a entrega.</p>
          <a className={styles.action} href="#processo">Como funciona</a>
        </div>
      </div>
    </section>
    <div className={styles.frame}>
      <section id="servico" className={styles.intro}><h2>Uma proposta pronta para decidir. <span>Veja quais peças comprar, de quem e por quanto, com as pendências sinalizadas antes da aprovação.</span></h2></section>
      <section id="processo" className={styles.process}>
        <div className={styles.processNav}><h2>Da lista à entrega.</h2><nav aria-label="Etapas da reposição">{steps.map((step, i) => <a href={'#etapa-' + i} key={step.title} aria-current={active === i ? "step" : undefined}>{step.title}</a>)}</nav></div>
        <div>{steps.map((step, i) => <article key={step.title} id={'etapa-' + i} ref={el => { panels.current[i] = el; }} data-step={i} className={styles.stage}>
          <Preview index={i}/><h3>{step.heading}</h3><p>{step.copy}</p>
        </article>)}</div>
      </section>
      <footer className={styles.footer}><Layers3 size={32} aria-hidden="true"/><h2>Vértice Compras</h2><a className={styles.action} href="#inicio">Voltar ao início</a></footer>
    </div>
  </main>;
}

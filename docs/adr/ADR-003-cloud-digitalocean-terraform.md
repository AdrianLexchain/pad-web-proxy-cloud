# ADR-003: Migrarea în DigitalOcean: droplet-uri cu containere, PostgreSQL și Valkey gestionate, Terraform

**Stare:** acceptat (lab3-v1.0). Infrastructura este descrisă complet în cod, dar **nu a fost provizionată** (nu a fost folosit un cont cloud).

## Context
Proiectul #3 cere migrarea Proiectului #2 pe instanțe virtuale ale unui furnizor cloud, cu reverse proxy și diagramă (opțiunea 2), plus extra: CI/CD, containere, un serviciu gestionat în locul SGBD/cache și provizionare automată (IaC). Sistemul are 6 componente (proxy, 3 DW, PostgreSQL, Redis), deci cel mult 6 instanțe.

## Decizie
- **Furnizor: DigitalOcean**, regiunea `fra1`. Credit gratuit prin GitHub Student Developer Pack, prețuri fixe și simple, API și provider Terraform oficial; noțiunile (droplet, VPC, firewall, managed database) se mapează direct pe EC2/VPC/Security Group/RDS din AWS.
- **4 droplet-uri (IaaS):** 1 proxy (public, port 80) și 3 noduri DW (doar rețea privată). Pe fiecare rulează un **container Docker** cu imaginea construită în CI și publicată în GHCR.
- **Servicii gestionate:** PostgreSQL 16 în locul containerului `postgres`, Valkey 8 (fork compatibil cu protocolul Redis, care a înlocuit Redis gestionat la DigitalOcean) în locul containerului `redis`. Conexiuni TLS cu certificatul CA al clusterului; acces permis prin firewall de bază de date doar tag-urilor `pad-dw`, respectiv `pad-proxy`.
- **Terraform** creează VPC, tag-uri, clusterele, baza `warehouse`, utilizatorul `dw`, droplet-urile, firewall-urile și proiectul. **cloud-init** instalează Docker, scrie configurația (fișiere `0600`) și pornește containerul.
- **CI/CD:** GitHub Actions. CI la fiecare push: lint, teste (cu PostgreSQL și Redis reale), `terraform validate`, stiva compose end-to-end. CD rulează doar după CI reușit pe `main`: imagini în GHCR, `terraform apply`, actualizare rolling nod cu nod. CD este dezactivat până la configurarea secretelor.

## Alternative analizate
- **AWS (EC2, RDS, ElastiCache) / Azure:** mai multe servicii, dar configurare IAM mai lungă și risc de cost la un cont de student.
- **DigitalOcean Kubernetes sau App Platform (containere ca serviciu):** elimină administrarea VM-urilor, dar ascunde exact pașii ceruți de opțiunea 2 (instanțe, copiere aplicații, reverse proxy) și costă un cluster în plus.
- **Load Balancer gestionat în fața proxy-ului:** ar elimina punctul unic de eșec al proxy-ului, dar ar dubla rolul de load balancing pe care proiectul îl implementează singur.

## Consecințe
- Infrastructura se poate recrea identic (`terraform apply`) sau șterge (`terraform destroy`); aceeași configurație servește și ca scenariu de recuperare în caz de dezastru.
- Baza și cache-ul au backup, actualizări și monitorizare gestionate de furnizor; nodurile DW rămân fără stare.

## Limita cunoscută
Proxy-ul rămâne o singură instanță (punct unic de eșec, întrerupere scurtă la actualizarea lui). Secretele de conexiune ajung în `user_data` al droplet-ului (metadate vizibile din cont); varianta mai bună ar fi un manager de secrete. Valorile exacte ale provider-ului (motorul `valkey`, dimensiunile) sunt verificate doar sintactic de `terraform validate`, nu printr-un `apply` real.

# Build queue

Status of the current build queue. Wording that is drawn from a public source stays "researched (public source)" until a qualified reviewer records a sign-off. The workspace label stays "source not confirmed". The banner stays "Statutory wording not yet reviewed by a qualified reviewer".

| Item | Status |
| --- | --- |
| 1. Housekeeping: merge the Postgres image cache, close docs PRs already on main | done |
| 2. Navigator restructure: note classes, report options, outputs, hide unbuilt, notes library | done |
| 3. Legal form dropdown and suffix rules | done |
| 4. Two signatories | done |
| 5. Directors' report required items | done |
| 6. Remuneration citation | done |
| 7. Compilation report letterhead | done. The compilation date and signatory block FINAL until both are recorded |
| 8. Particulars slots | done. The four columns and share capital by class are typed inputs on Notes. A Yes with an empty slot blocks FINAL |
| 9. Period message | done |
| 10. Dashboard work queue | done. Shared formatter and the key figures card |
| 11. Prior-year comparatives | done. Readers merged in #153. An open draft may replace the column and undo the first period after z2a3b4c5d6 |
| 12. Trial balance re-adopt | done. Readers map adjustments_basis_trial_balance_id. Preview lists each journal. Final, locked, and frozen refuse. Pack date, overlap, and contiguity apply. Uploads block a span longer than 18 months |
| 13. Roll forward | done. Start next year copies the latest final column onto the next period. The dialog lists what carries and what the preparer must do |
| 14. Drafts list | done. Version number, status, locked or frozen. Open stays on ?section= |
| 15. Statement of income and retained earnings | done. Printed from the retained-earnings roll-forward when that check passes and share capital and share premium are unchanged |
| Notes, after item 15, in this order: dividends (done. The note prints the recorded interim and recommended amounts, or a recorded nil. It does not use the trial-balance dividends line); taxation (done. Optional for a small entity, left out until the practice adds it. The tax charge and the corporation-tax balance repeat the face); stocks (done. Optional for a small entity. One line under the existing stocks policy repeats the face amount); defined-contribution pension (done. Optional for a small entity, left out until the practice adds it and posts the charge. Kastree does not calculate the charge. The retirement-benefit commitment note is unchanged); controlling party (done. One sentence on the related-party note. A blank name prints “the directors”. A recorded name prints that name. The note still appears on the same answers as before); government grants (done. Optional for a small entity, left out until the practice adds it and posts the grant. Kastree does not calculate the grant. A short particular is printed only when the practice has written one); provisions other than tax (done. Optional for a small entity, left out until the practice adds it and posts the provision. Kastree does not calculate the provision. A particular is printed only when the practice has written one. When a provisions line is on the face, the posted amount is printed only when it is that line); deferred tax (done. Optional for a small entity, left out until the practice adds it and posts the amount. Kastree does not calculate deferred tax. The taxation policy is unchanged); fair-value designation (done. The existing yes is unchanged. A Yes prints the recorded particular on the debtors note. A blank particular with that Yes blocks FINAL. A No leaves the debtors note unchanged); more than one statement line (done. The existing yes is unchanged. A Yes prints each recorded line on the note that owns that face line. Each amount must be that face line. A Yes that does not tie blocks FINAL. A No leaves the notes unchanged); combined format lines (done. The existing yes is unchanged. A Yes prints the recorded particular on the accounting policies note. A blank particular with that Yes blocks FINAL. A No leaves the policies note unchanged); set-off (done. The existing yes is unchanged. A Yes prints the recorded particular on the accounting policies note. A blank particular with that Yes blocks FINAL. A No leaves the policies note unchanged). Blocks that are not required for a small entity are labelled "optional for a small entity" and default off. Required rows keep today's behaviour. Deferred tax and provisions are ranked above the rare rows | approved. Dividends, taxation, stocks, the defined-contribution pension charge, the controlling-party sentence, government grants, provisions other than tax, deferred tax, fair-value designation, more than one statement line, combined format lines, and set-off built. The notes rows in this design are built |
| Optional cash flow statement, after those notes | done. Indirect only. Off until the practice switches it on. Opening cash is the prior cash balance, including overdrafts repayable on demand. A first period uses opening cash of zero and says so. The statement is withheld when it does not reconcile. Golden figures are unchanged |
| Larger frameworks (medium and large, full FRS 102) and prepared for audit | approved, not started |
| ESG and sustainability reporting | later pack, approved as its own design, not started |
| 16. Correction after final | design waiting approval |
| 17. Earlier-edition pack | design waiting approval |
| 18. Infrastructure | design waiting approval. Pull-request tests already run. The Product 1 clients and companies policy change is a migration and is not written. Account ownership is outside the repository |
| Deferred: disclosures library with Excel import and export; outputs matrix with Excel; per-statement options panel; in-review state with a reviewer role; fixed assets input; density option; iXBRL; other packs; consolidation; e-signatures | deferred |

Housekeeping left pull request 49 open. Its environment changes are not on main. The prior-year design is on main in pull request 113, and the trial-balance switch design is on main in pull request 111. Pull request 103 is closed.

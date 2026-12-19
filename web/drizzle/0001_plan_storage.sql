ALTER TABLE "plans" ALTER COLUMN "adopted_at" SET DEFAULT now();--> statement-breakpoint
ALTER TABLE "plans" ALTER COLUMN "adopted_at" SET NOT NULL;--> statement-breakpoint
ALTER TABLE "plans" ADD COLUMN "plan_enc" "bytea" NOT NULL;--> statement-breakpoint
ALTER TABLE "plans" ADD COLUMN "source_report_id" uuid;--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_source_report_id_reports_id_fk" FOREIGN KEY ("source_report_id") REFERENCES "public"."reports"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plans" DROP COLUMN "rules";--> statement-breakpoint
ALTER TABLE "plans" DROP COLUMN "targets";--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_cycle_no_positive" CHECK ("plans"."cycle_no" >= 1);
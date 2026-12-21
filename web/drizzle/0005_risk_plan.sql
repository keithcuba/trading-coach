ALTER TABLE "traders" ADD COLUMN "risk_per_trade_usd" numeric(10, 2);--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "reward_r" numeric(5, 2);--> statement-breakpoint
ALTER TABLE "traders" ADD CONSTRAINT "traders_risk_per_trade_positive" CHECK ("traders"."risk_per_trade_usd" IS NULL OR "traders"."risk_per_trade_usd" > 0);--> statement-breakpoint
ALTER TABLE "traders" ADD CONSTRAINT "traders_reward_r_positive" CHECK ("traders"."reward_r" IS NULL OR "traders"."reward_r" > 0);
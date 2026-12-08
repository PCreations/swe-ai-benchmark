import { Module } from '@nestjs/common'
import { ServeStaticModule } from '@nestjs/serve-static'
import { join } from 'node:path'
import { HealthController } from './health/health.controller'
import { PlatformModule } from './platform/platform.module'

@Module({
  imports: [
    PlatformModule.register(),
    ServeStaticModule.forRoot({ rootPath: join(__dirname, '..', 'dist-web'), exclude: ['/api/{*path}'] }),
  ],
  controllers: [HealthController],
})
export class AppModule {}
